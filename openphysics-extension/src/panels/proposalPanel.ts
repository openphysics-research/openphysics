import * as vscode from "vscode";
import { BackendClient } from "../backendClient";
import { NodeEditProposal, ProposalEnvelope, targetErrorText } from "../types";
import {
  proposalCards,
  proposalLandedMessage,
  proposalPanelClientScript,
  proposalPanelStyles,
} from "../proposalView";
import { baseStyles, nonce, webviewDistRoot, webviewVendorRoot } from "./shared";
import { smartFieldKatexAssets, smartFieldScriptUri } from "./smartField";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";

type ClientProvider = () => Promise<BackendClient | undefined>;

/** The words for a press that failed, by its kind. */
const ACCEPT_FAILED = "Could not accept the proposal.";
const REJECT_FAILED = "Could not reject the proposal.";

/**
 * The proposal vestibule's review surface: every pending node-edit proposal,
 * each shown as a diff of the subject's live values against the proposed ones,
 * with the two verbs that settle it.
 *
 * The host computes the diff (`proposalView.proposalCards`) and posts the cards
 * as data; the webview builds the DOM, renders the prose, and binds the
 * buttons. Accepting routes through the human edit path, so the
 * substantive-edit cascade fires as it would for a hand edit — the panel
 * therefore refreshes rather than patching a card in place.
 *
 * Every press is answered: with the list, a refusal by the buttons, or, after
 * an accept, one line on what landed. A node with a flag of its own offers
 * the combined accept, which accepts and then clears the answered node's flag
 * with the proposal's rationale as the reason; the accept route stays a pure
 * edit.
 */
export class ProposalPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsProposals";

  protected readonly options: WebviewPanelOptions;

  constructor(
    private readonly context: vscode.ExtensionContext,
    private readonly clientProvider: ClientProvider,
    private readonly appendLine: (line: string) => void,
    private readonly openNodeInspector?: (label: string) => Promise<void>,
  ) {
    super();
    this.options = {
      viewType: ProposalPanel.viewType,
      title: "OpenPhysics Proposals",
      viewColumn: vscode.ViewColumn.Active,
      localResourceRoots: [webviewVendorRoot(context), webviewDistRoot(context)],
    };
  }

  /** One proposal id to reveal on the next render — an inbox card's deep link.
   *  Consumed by that render so a later refresh does not re-flash it. */
  private focusId?: number;

  /** The entries last listed; undefined until a list has been read. A press
   *  takes its card's entry from here before anything is sent, since the
   *  accept's own write refreshes the list. A proposal an accept or a
   *  rejection settled leaves it at once. */
  private entries?: NodeEditProposal[];

  /** The number of the last list read begun, and of the latest one whose
   *  answer was applied. */
  private listReadsBegun = 0;
  private listReadApplied = 0;

  async open(focusId?: number): Promise<void> {
    if (Number.isFinite(focusId)) {
      this.focusId = Number(focusId);
    }
    this.ensurePanel();
    await this.refresh();
  }

  /** Read the list again and post it. Several reads can be under way at once
   *  (an event and a press's own refresh); an answer is applied, held and
   *  posted, unless a read begun after it has already been applied, so a late
   *  answer never draws again a card a newer one settled. */
  async refresh(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    let client: BackendClient | undefined;
    try {
      client = await this.clientProvider();
    } catch (error) {
      this.appendLine(`Proposals: list failed: ${describe(error)}`);
    }
    if (!client) {
      this.postHeldList();
      return;
    }
    const read = ++this.listReadsBegun;
    try {
      const proposals = await client.listProposals();
      if (read > this.listReadApplied) {
        this.listReadApplied = read;
        this.entries = proposals;
        const focusId = this.focusId;
        this.focusId = undefined;
        this.post("proposals", {
          proposals: proposalCards(proposals),
          ...(focusId !== undefined ? { focusId } : {}),
        });
      }
    } catch (error) {
      this.appendLine(`Proposals: list failed: ${describe(error)}`);
      this.postHeldList();
    }
  }

  /** A proposal an accept or a rejection settled leaves the list held, so a
   *  refresh that cannot read the list does not draw its card again. */
  private dropHeld(id: number): void {
    if (this.entries !== undefined) {
      this.entries = this.entries.filter((candidate) => candidate.id !== id);
    }
  }

  /** A refresh that cannot read the list posts the list it holds, so that no
   *  press is left unanswered and no card is left with its buttons dead. */
  private postHeldList(): void {
    if (this.entries !== undefined) {
      this.post("proposals", { proposals: proposalCards(this.entries) });
    }
  }

  protected handleError(error: unknown): void {
    const message = describe(error);
    this.appendLine(message);
    vscode.window.showErrorMessage(`OpenPhysics proposal action failed: ${message}`);
  }

  protected async handleMessage(message: any): Promise<void> {
    if (message?.type === "open-flag-source" && typeof message.label === "string" && message.label) {
      await this.openNodeInspector?.(message.label);
      return;
    }
    const id = Number(message?.id);
    if (!Number.isFinite(id)) {
      return;
    }
    const kind = message.type;
    if (kind !== "accept" && kind !== "accept-clear" && kind !== "reject") {
      return;
    }
    // The pressed card's entry, taken before anything is sent.
    const entry = this.entries?.find((candidate) => candidate.id === id);
    const clearToken = message.flag_token;
    if (kind === "accept-clear" && (typeof clearToken !== "string" || !clearToken)) {
      await this.refresh();
      this.post("proposal-error", { id, message: ACCEPT_FAILED });
      return;
    }
    // A provider that throws has no engine to ask, as one that has none.
    let client: BackendClient | undefined;
    try {
      client = await this.clientProvider();
    } catch (error) {
      this.appendLine(`Proposals: settle ${id} failed: ${describe(error)}`);
    }
    if (!client) {
      this.post("proposal-error", { id, message: kind === "reject" ? REJECT_FAILED : ACCEPT_FAILED });
      return;
    }
    if (kind === "accept" || kind === "accept-clear") {
      await this.accept(client, id, entry, kind === "accept-clear" ? clearToken : undefined);
      return;
    }
    // Optional: the reason is recorded on the audit row, and a proposal the
    // user simply does not want needs no argument. Dismissing the box is a
    // cancel, so a stray Escape never discards someone's work; the list
    // answers it.
    const reason = await vscode.window.showInputBox({
      title: "Reject proposal",
      prompt: "Why? Recorded with the rejection. Leave empty to reject without a reason.",
      ignoreFocusOut: true,
    });
    if (reason === undefined) {
      await this.refresh();
      return;
    }
    const trimmed = reason.trim();
    await this.settle(
      id,
      () => client.rejectProposal(id, trimmed || undefined),
      REJECT_FAILED,
    );
  }

  /** Settle the proposal and its optional flag clear in one request. */
  private async accept(
    client: BackendClient,
    id: number,
    entry: NodeEditProposal | undefined,
    clearToken?: string,
  ): Promise<void> {
    let result: ProposalEnvelope;
    try {
      result = await client.acceptProposal(id, clearToken === undefined ? undefined : {
        flag_token: clearToken,
        reason: entry?.rationale,
      });
    } catch (error) {
      this.appendLine(`Proposals: settle ${id} failed: ${describe(error)}`);
      await this.refresh();
      this.post("proposal-error", { id, message: describe(error) });
      return;
    }
    if (result && result.ok === false) {
      await this.refresh();
      this.post("proposal-error", { id, message: targetErrorText(result.errors) || ACCEPT_FAILED });
      return;
    }
    this.dropHeld(id);
    // The line follows the refresh, as a refusal does.
    await this.refresh();
    const line = proposalLandedMessage(entry, result?.node, result?.clear);
    if (line !== null) {
      this.post("proposal-landed", { id, line });
    }
  }

  /** Run one settle call, surfacing a domain refusal by the buttons that raised
   *  it rather than as a toast, then refresh so the settled card leaves. */
  private async settle(
    id: number,
    call: () => Promise<{ ok: boolean; errors?: Array<{ message: string }> }>,
    fallback: string,
  ): Promise<void> {
    let failure: string | null = null;
    try {
      const result = await call();
      if (result && result.ok === false) {
        failure = targetErrorText(result.errors) || fallback;
      }
    } catch (error) {
      this.appendLine(`Proposals: settle ${id} failed: ${describe(error)}`);
      failure = describe(error);
    }
    if (failure === null) {
      this.dropHeld(id);
    }
    // Refresh first: the re-render rebuilds the card with an empty error span,
    // so a message posted before it would be wiped. A refused settle leaves the
    // proposal pending, so the card it belongs to is still there to carry it.
    await this.refresh();
    if (failure !== null) {
      this.post("proposal-error", { id, message: failure });
    }
  }

  protected renderHtml(webview: vscode.Webview): string {
    const token = nonce();
    const katex = smartFieldKatexAssets(this.context, webview);
    const smartFieldSrc = smartFieldScriptUri(this.context, webview).toString();
    return `<!doctype html>
<html>
<head>
  <meta charset="UTF-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${token}'; style-src 'unsafe-inline' ${webview.cspSource}; font-src ${webview.cspSource} data:;">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="stylesheet" href="${katex.cssHref}">
  <style>
    ${baseStyles()}
    ${proposalPanelStyles()}
  </style>
</head>
<body>
  <div id="content"></div>
  <script nonce="${token}" src="${katex.scriptSrc}"></script>
  <script nonce="${token}" src="${smartFieldSrc}"></script>
  <script nonce="${token}">${proposalPanelClientScript()}</script>
</body>
</html>`;
  }
}

function describe(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
