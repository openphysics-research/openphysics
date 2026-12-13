import * as vscode from "vscode";
import { HUMANIZE_LABEL_SCRIPT } from "../labels";
import { readFlagPresentation } from "../flagView";
import { AttentionItem, ChangeRow, NodeEditProposal, targetErrorText, TargetEnvelope, TargetRow } from "../types";
import { rationaleSummary } from "../proposalView";
import { isProjectPagePath, settingNameOf, showsLiterally } from "../stagedSettings";
import { OpenPhysicsEventName, TypedEventRegistry } from "../api/typedEvents";
import { baseStyles, nonce, webviewDistRoot, webviewVendorRoot } from "./shared";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import { WorkflowPanelDeps, isRecord, sameJson } from "./_workflowShared";
import { readinessFocus } from "./settingsPanel";
import { resolveStagedSettings } from "./stagedSettingResolve";
import { TARGET_TYPE_MEMBERS } from "../generated/vocab";
import {
  coerceTargetFieldValue,
  parseStageFieldId,
  parseTargetFieldId,
  splitStageRows,
  TARGET_FIELD_SPECS,
  targetEditorStyles,
  validateTargetReady,
} from "./targetEditor";
import { keyedListClientScript, keyedListStyles } from "../keyedListView";
import {
  skillCommandPrefix,
  TARGET_ACTIVE_HOVER,
  TARGET_INCOMPLETE_REPORT_HOVER,
  TARGET_INCOMPLETE_REPORT_LABEL,
  TARGET_STATE_HOVERS,
  TARGET_TYPE_HOVERS,
} from "../vocabLabels";
import {
  isSmartFieldSaveRequest,
  smartFieldError,
  smartFieldKatexAssets,
  SmartFieldKatexAssets,
  smartFieldSaved,
  smartFieldScriptUri,
  smartFieldStyles,
} from "./smartField";
import {
  acceptBlockedConfirmationMessage,
  attentionInlineResolve,
  attentionPrimaryAction,
  attentionTypeIcon,
  attributionCue,
  cascadeSummary,
  changeCategory,
  changeSummary,
  coarseActor,
  collapseConfigAutosaveRuns,
  confirmedCompletedIds,
  deleteConfirmationMessage,
  dependentLabels,
  editRequiresLoopSupersede,
  flaggedSuggestedNodes,
  handCompleteConfirmationMessage,
  JUDGMENT_RUN_EXPAND_TITLE,
  judgmentItemLine,
  judgmentItemLink,
  judgmentRunSummary,
  orderTargets,
  partitionByGating,
  PULSE_CATEGORIES,
  PULSE_TAXONOMY,
  pulseRowKey,
  reconcileOrder,
  resumeConfirmationMessage,
  sharingLinkFocus,
  skillTokenSegments,
  supersedeLoopConfirmationMessage,
  targetDepStatus,
  targetMarksIncompleteReport,
  tierMeta,
  unmetDependencies,
  withVersionMismatch,
  RELEASE_NOTES_ITEM_ID,
  unseenReleaseVersion,
  withReleaseNotes,
} from "../dashboardModel";
import {
  RELEASE_NOTES_COMMAND,
  RELEASE_NOTES_SEEN_KEY,
  markReleaseNotesSeen,
  shippedReleaseVersion,
} from "../releaseNotes";
import type { InboxBodySegment } from "../dashboardModel";

/**
 * The OpenPhysics dashboard.
 *
 * Mission control's home surface: a slim **status strip**, the **attention inbox**
 * and **activity pulse** bounded above, and the **targets board** extending
 * infinitely below.
 *
 * Division of labour: every decision worth testing (tier metadata, the pulse
 * category/summary projection, the user-ordering merge, advisory-dep resolution,
 * the confirm-done → Done derivation) lives in `../dashboardModel`, computed
 * host-side; the webview script is a renderer + view-state holder. The inbox and
 * pulse reconcile by id through `OPKeyedList` (no clear-and-rebuild), so an
 * attribution refinement sharpens a pulse row in place and a resolved inbox item
 * fades — the streaming surfaces never re-flash. The board is a guarded full
 * rebuild (it carries drag/edit state, not a stream).
 */

const INBOX_INLINE_CAP = 5;
const ORDER_STATE_KEY = "openphysics.dashboard.targetOrder";
const PULSE_HEIGHT_KEY = "openphysics.dashboard.pulseHeight";
// The persistent pulse filter is a set of disabled `category:bucket` type keys
// (see dashboardModel.pulseRowKey); filtering is client-side over a wide window.
const PULSE_DISABLED_KEY = "openphysics.dashboard.pulseDisabledTypes";
const PULSE_FETCH_LIMIT = 80;
const INBOX_ERROR_RECEIPT_TIMEOUT_MS = 5_000;
const ALLOW_DISPATCH_LABEL = "Allow";

// Every SSE frame (any of these names) proves the daemon is alive; the webview
// injects the daemon-absence item itself when the stream goes quiet past its
// threshold. The data-bearing subset additionally drives a targeted refetch.
const LIVENESS_EVENTS: OpenPhysicsEventName[] = [
  "hello",
  "skill_library_reloaded",
  "targets_changed",
  "nodes_changed",
  "briefs_changed",
  "cluster_graph_changed",
  "settings_changed",
  "changes_changed",
  "attention_changed",
  "liveness_changed",
  "state_changed",
  "heartbeat",
];

interface DashboardData {
  targets: TargetRow[];
  attention: AttentionItem[];
  changes: ChangeRow[];
  /** Pending node-edit proposals, one inbox card each. */
  proposals: NodeEditProposal[];
}

interface LoopDispatchRequest {
  target_id: string;
  revision: number;
  role_set: string;
  refusal_id: string;
  retires: string[];
}

function readLoopDispatchRequest(itemId: string, value: unknown): LoopDispatchRequest | null {
  if (!isRecord(value)) {
    return null;
  }
  const { target_id, revision, role_set, refusal_id, retires } = value;
  if (
    typeof target_id !== "string" || !target_id ||
    typeof revision !== "number" || !Number.isInteger(revision) ||
    typeof role_set !== "string" || !role_set ||
    typeof refusal_id !== "string" || !refusal_id || itemId !== `loop_dispatch:${refusal_id}` ||
    !Array.isArray(retires) || !retires.every((id: unknown) => typeof id === "string")
  ) {
    return null;
  }
  return { target_id, revision, role_set, refusal_id, retires };
}

interface InboxItemModel {
  id: string;
  tier: number;
  tierLabel: string;
  /** The daemon's derivation type (`target_blocked`, `flag`, …). Routes the
   *  follow-link to the specific card affordance the item's body names. */
  type: string;
  /** Type glyph — what kind of thing needs attention; severity reads from the
   *  tier divider + accent, so the icon never repeats it. */
  icon: string;
  accent: string;
  title: string;
  literalTitle: boolean;
  /** Expandable detail prose; null when the title says it all. */
  body: string | null;
  /** `body` split into its plain runs and the skill invocations between them.
   *  The row builds a mount per plain run and a chip per invocation. */
  bodySegments: InboxBodySegment[];
  primaryLabel: string;
  primaryKind: string;
  /** The row settles this item itself, with inline Accept / Reject buttons. */
  inlineResolve: boolean;
  /** The staged settings edit the row shows, which its Accept and Reject name;
   *  null where the engine serves none. */
  editToken: string | null;
  /** The refusal shown by the row's Allow button. */
  loopDispatch?: LoopDispatchRequest | null;
  ackable: boolean;
  downstream: number | null;
  proposalFlag?: "direct" | "inherited";
  flagInheritedFrom?: string;
  link: {
    kind: string;
    label?: string;
    targetId?: string;
    entryId?: string;
    checkId?: string;
    path?: string;
    proposalId?: number;
    /** `sharing` links: the origin whose history opens, and the checkpoints an
     *  arrival item lists, marked there. */
    originId?: string;
    checkpoints?: string[];
  };
}

interface PulseRowModel {
  id: number;
  category: string;
  /** `category:bucket` key the client-side persistent filter matches against. */
  key: string;
  actor: string;
  cue: string;
  cueTitle: string;
  time: string;
  text: string;
  link: { kind: string; label?: string; targetId?: string };
  /** Cascade rows only: the affected node labels, revealed on expand. */
  affected?: string[];
  /** A dispatch's judgment run only: one line for each thing it judged,
   *  revealed on expand. */
  judged?: JudgedItemModel[];
}

/** One line of an expanded judgment run: `before` «label» `after`, the label a
 *  link where the item can open something. */
interface JudgedItemModel {
  before: string;
  label: string;
  after: string;
  link: { kind: string; label?: string; targetId?: string };
}

interface TargetCardModel {
  id: string;
  label: string;
  type: string;
  state: string;
  /** The pill reads "incomplete report" in place of the state, and the card
   *  wears its mark; the state, and so every control, stays `inflight`'s. */
  incompleteReport: boolean;
  active: boolean;
  deliverables: string[];
  suggestedStages: string[];
  /** The stored `suggested_stages` field as independently editable Stages. */
  stageRows: string[];
  suggestedNodes: string[];
  suggestedArtifacts: string[];
  oneOffInstructions: string[];
  makePlan: boolean;
  /** Dependency target labels (for the editor); `dependencies` carries status. */
  dependencyLabels: string[];
  dependencies: Array<{ label: string; complete: boolean; known: boolean; state: string | null }>;
  unmetCount: number;
  /** Suggested nodes on this target that are currently flagged. */
  flaggedSuggested: string[];
  suggestedNodeFlags: Record<string, ReturnType<typeof readFlagPresentation>>;
  confirmed: boolean;
  /** Staged agent patch awaiting the user's accept/reject, or null. Its
   *  `editToken` names it, null where the engine serves none. */
  pendingEdit: {
    fields: Record<string, unknown>;
    proposedAt: string | null;
    editToken: string | null;
  } | null;
  /** ISO timestamp of the target's last modification; orders the Done section. */
  lastModifiedAt: string;
  /** The last write this card refused, or null. Travels on the model so every
   *  render reproduces it from state rather than a writer racing the repaint. */
  error: string | null;
}

export class DashboardPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsDashboard";

  private data: DashboardData = { targets: [], attention: [], changes: [], proposals: [] };

  private readonly dispatchesInFlight = new Set<string>();
  private nextInboxErrorDelivery = 0;
  private readonly inboxErrorsInFlight = new Map<number, { message: string; timeout: NodeJS.Timeout }>();

  /** Per-target write refusals, by target id. The board renders these off the
   *  card model, so a refusal is a piece of host state the next render pulls —
   *  not something a writer has to push into the DOM after the repaint that
   *  would have wiped it. Set on a rejection, dropped on a success. */
  private readonly errorsByTargetId = new Map<string, string>();

  protected readonly options: WebviewPanelOptions;

  constructor(
    private readonly deps: WorkflowPanelDeps,
    private readonly registry: TypedEventRegistry
  ) {
    super();
    this.options = {
      viewType: DashboardPanel.viewType,
      title: "OpenPhysics Dashboard",
      viewColumn: vscode.ViewColumn.Active,
      // KaTeX assets for the target editor's TeX render-on-blur smart-fields,
      // plus dist/ for the smart-field runtime bundle.
      localResourceRoots: [webviewVendorRoot(deps.context), webviewDistRoot(deps.context)],
    };
  }

  protected attachSubscriptions(): Array<() => void> {
    const unsubscribes: Array<() => void> = [];
    for (const name of LIVENESS_EVENTS) {
      unsubscribes.push(
        this.registry.subscribe(name, () => this.onEvent(name))
      );
    }
    return unsubscribes;
  }

  async open(): Promise<void> {
    this.ensurePanel();
    const px = this.deps.context.workspaceState.get<number>(PULSE_HEIGHT_KEY);
    if (typeof px === "number" && px > 0) {
      this.post("pulse-height", { px });
    }
    await this.reloadAll();
  }

  /** Deep-link entry: open (or reveal) the dashboard focused on one target
   * card — the graph viewer's region workbench lands here. */
  async openAtTarget(targetId: string): Promise<void> {
    await this.open();
    this.post("focus-target", { id: targetId });
  }

  async refresh(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    this.publishEngineState();
    this.postInbox();
    this.postPulse();
    this.postTargets();
  }

  protected handleError(error: unknown): void {
    const message = this.logActionError(error);
    vscode.window.showErrorMessage(message);
  }

  private logActionError(error: unknown): string {
    const message = `OpenPhysics dashboard action failed: ${formatError(error)}`;
    this.deps.appendLine(message);
    return message;
  }

  protected onPanelDisposed(): void {
    for (const deliveryId of this.inboxErrorsInFlight.keys()) {
      this.finishInboxActionError(deliveryId, false);
    }
  }

  protected renderHtml(webview: vscode.Webview): string {
    return dashboardHtml(
      smartFieldKatexAssets(this.deps.context, webview),
      smartFieldScriptUri(this.deps.context, webview).toString(),
      webview
    );
  }

  // ---- event routing -------------------------------------------------------

  private onEvent(name: OpenPhysicsEventName): void {
    if (!this.hasPanel) {
      return;
    }
    // Any frame proves liveness; the webview clears its daemon-down state.
    this.post("alive", {});
    if (name === "attention_changed" || name === "targets_changed") {
      void this.reloadAttention().then((applied) => {
        if (applied) {
          this.postInbox();
        }
      });
    }
    if (name === "changes_changed" || name === "nodes_changed") {
      void this.reloadChanges().then(() => this.postPulse());
    }
    if (name === "nodes_changed") {
      // Node-set changes update the suggested-node dropdown options; the
      // refreshed flagged set re-posts the pulse so the growth chip's
      // flagged count is never a beat behind the event that changed it. The
      // targets reload rides along so this branch's `targets` post carries the
      // stored rows rather than whatever the cache last saw.
      void Promise.all([this.reloadNodeLabels(), this.reloadTargets()]).then(() => {
        this.postTargets();
        this.postPulse();
      });
      // A node write settles proposals (accepting one is a node write) and can
      // strand others against text that has moved.
      void this.reloadProposals().then(() => this.postInbox());
    }
    if (name === "targets_changed") {
      void this.reloadTargets().then(() => {
        this.postTargets();
        // target states feed the inbox (blocked/draft/completed gates) too
        this.postInbox();
      });
    }
    if (name === "briefs_changed") {
      // A report or a brief moves no target row, yet it decides a card's
      // incomplete-report mark, which the targets read serves. The board is
      // posted only where the read changed what the page is given: a Critic's
      // judgments move the briefs at every product and the rows seldom.
      void this.reloadTargets().then((changed) => {
        if (changed) {
          this.postTargets();
        }
      });
    }
    if (name === "settings_changed" || name === "state_changed") {
      this.publishEngineState();
    }
    if (name === "liveness_changed") {
      void this.reloadAgents().then(() => this.publishEngineState());
    }
  }

  // ---- data loading --------------------------------------------------------

  private async reloadAll(): Promise<void> {
    const client = await this.deps.clientProvider();
    if (!client) {
      await this.refresh();
      return;
    }
    await Promise.all([
      this.reloadTargets(),
      this.reloadNodeLabels(),
      this.reloadAttention(),
      this.reloadProposals(),
      this.reloadChanges(),
      this.reloadAgents(),
    ]);
    await this.refresh();
  }

  /** The number of the last targets read begun, and of the latest one whose
   *  answer was applied. */
  private targetReadsBegun = 0;
  private targetReadApplied = 0;

  /** Read the targets again. Several reads can be under way at once (an event
   *  and a write's own reload); an answer is applied unless a read begun after
   *  it has already been applied, so a late answer never overwrites a newer
   *  one, and a newer read that fails leaves the earlier answer standing.
   *  Answers whether this read's answer was applied and changed what the
   *  board's post would give the page. */
  private async reloadTargets(): Promise<boolean> {
    const client = await this.deps.clientProvider();
    if (!client) {
      return false;
    }
    const read = ++this.targetReadsBegun;
    try {
      const targets = await client.listTargets();
      if (read > this.targetReadApplied) {
        this.targetReadApplied = read;
        const before = JSON.stringify(this.targetsMessage());
        this.data.targets = targets;
        return JSON.stringify(this.targetsMessage()) !== before;
      }
    } catch (error) {
      this.deps.appendLine(`Dashboard: listTargets failed: ${formatError(error)}`);
    }
    return false;
  }

  /** Graph-node labels feeding the target editor's suggested-node dropdown. */
  private nodeLabels: string[] = [];
  private nodeFlags = new Map<string, ReturnType<typeof readFlagPresentation>>();
  private nodeReadsBegun = 0;
  private nodeReadApplied = 0;

  private async reloadNodeLabels(): Promise<void> {
    const read = ++this.nodeReadsBegun;
    const client = await this.deps.clientProvider();
    if (!client) {
      return;
    }
    try {
      const nodes = await client.listNodeSummaries();
      if (read < this.nodeReadApplied) return;
      this.nodeReadApplied = read;
      this.nodeLabels = nodes.map((node) => node.label);
      this.nodeFlags = new Map(nodes
        .filter((node) => node.flagged)
        .map((node) => [node.label, readFlagPresentation(node)]));
    } catch (error) {
      this.deps.appendLine(`Dashboard: listNodeSummaries failed: ${formatError(error)}`);
    }
  }

  private attentionReadsBegun = 0;
  private attentionReadApplied = 0;

  private async reloadAttention(): Promise<boolean> {
    const client = await this.deps.clientProvider();
    if (!client) {
      return false;
    }
    const read = ++this.attentionReadsBegun;
    try {
      const { items } = await client.attention();
      if (read > this.attentionReadApplied) {
        this.attentionReadApplied = read;
        this.data.attention = items;
        return true;
      }
    } catch (error) {
      this.deps.appendLine(`Dashboard: attention failed: ${formatError(error)}`);
    }
    return false;
  }

  private async reloadProposals(): Promise<void> {
    const client = await this.deps.clientProvider();
    if (!client) {
      return;
    }
    try {
      this.data.proposals = await client.listProposals();
    } catch (error) {
      this.deps.appendLine(`Dashboard: listProposals failed: ${formatError(error)}`);
    }
  }

  private async reloadChanges(): Promise<void> {
    const client = await this.deps.clientProvider();
    if (!client) {
      return;
    }
    try {
      // Fetch a wide recent window and filter client-side: the persistent filter
      // is a per-(category, op) type set the full popover toggles against, which
      // doesn't reduce to the server's flat `operations` include-list.
      this.data.changes = (
        await client.changes({ limit: PULSE_FETCH_LIMIT, collapseCascades: true })
      ).changes;
    } catch (error) {
      this.deps.appendLine(`Dashboard: changes failed: ${formatError(error)}`);
    }
  }

  /** Running main-thread presence for the status-strip indicator (band 3). */
  private agentPresence: { running: boolean; labels: string[] } = { running: false, labels: [] };

  private async reloadAgents(): Promise<void> {
    const client = await this.deps.clientProvider();
    if (!client) {
      return;
    }
    try {
      const sessions = await client.sessions();
      const running = sessions.filter(
        (s) =>
          s.session_kind === "main" &&
          typeof s.current_turn_started_at === "string" &&
          s.current_turn_started_at.length > 0,
      );
      const labels = running.map((s) =>
        typeof s.role_attribution === "string" && s.role_attribution
          ? s.role_attribution
          : "working",
      );
      this.agentPresence = { running: running.length > 0, labels };
    } catch (error) {
      this.deps.appendLine(`Dashboard: sessions failed: ${formatError(error)}`);
    }
  }

  // ---- persisted dashboard-only state -------------------------------------

  private savedOrder(): string[] {
    const raw = this.deps.context.workspaceState.get<string[]>(ORDER_STATE_KEY);
    return Array.isArray(raw) ? raw : [];
  }

  private async persistOrder(order: string[]): Promise<void> {
    await this.deps.context.workspaceState.update(ORDER_STATE_KEY, order);
  }

  /** The persistent set of disabled pulse type keys (`category:bucket`). */
  private disabledTypes(): string[] {
    const raw = this.deps.context.globalState.get<string[]>(PULSE_DISABLED_KEY);
    return Array.isArray(raw) ? raw : [];
  }

  // ---- render-model builders (host-side; the tested pure logic) ------------

  publishEngineState(): void {
    if (!this.hasPanel) return;
    const snapshot = this.deps.snapshotProvider();
    this.post("status", {
      connected: snapshot.connected === true,
      lastError: snapshot.lastError,
      agents: this.agentPresence,
      skillPrefix: skillCommandPrefix(snapshot.provider?.provider ?? null, snapshot.provider),
      backendUpdateAvailable: this.deps.getBackendUpdateAvailable(),
    });
  }

  /** Re-post the surfaces that read backend state: the toolbar's Upgrade button
   *  and the inbox, which carries the version-mismatch row. */
  notifyBackendStateChanged(): void {
    this.publishEngineState();
    this.postInbox();
  }

  private inboxModels(): InboxItemModel[] {
    // Three items are frontend-composed. The daemon-absence one is injected
    // webview-side on heartbeat loss (only the webview's liveness timer knows
    // about it); the version mismatch and the release-notes nudge are folded
    // in here, where the extension's own detect state and the per-user
    // record of which notes were read both live.
    const versionState = this.deps.getBackendVersionState();
    const items = withReleaseNotes(
      withVersionMismatch(this.data.attention, versionState),
      unseenReleaseVersion(versionState, this.deps.context.globalState.get<string>(RELEASE_NOTES_SEEN_KEY))
    );
    const targetIds = new Set(this.data.targets.map((target) => target.id));
    return items.map((item) => {
      const meta = tierMeta(item.tier);
      const action = attentionPrimaryAction(item);
      const downstream =
        typeof item.meta?.downstream_affected === "number" ? item.meta.downstream_affected : null;
      const missingDispatchTarget = item.type === "loop_dispatch"
        && !targetIds.has(item.deep_link?.target_id ?? "");
      const link = missingDispatchTarget ? { kind: "none" } : item.deep_link || { kind: "none" };
      const sharing = sharingLinkFocus(item);
      const editToken = item.meta?.edit_token;
      const path = typeof link.path === "string" ? link.path : undefined;
      const inlineResolve = attentionInlineResolve(item);
      const literalTitle = inlineResolve && path !== undefined && showsLiterally(settingNameOf(path));
      return {
        id: item.id,
        tier: item.tier,
        tierLabel: meta.label,
        type: item.type,
        icon: attentionTypeIcon(item.type),
        accent: meta.accent,
        title: item.title,
        literalTitle,
        titleSegments: literalTitle ? undefined : skillTokenSegments(item.title),
        body: item.body ?? null,
        bodySegments: skillTokenSegments(item.body),
        primaryLabel: missingDispatchTarget ? "" : action.label,
        primaryKind: missingDispatchTarget ? "none" : action.kind,
        inlineResolve,
        editToken: typeof editToken === "string" ? editToken : null,
        loopDispatch: item.type === "loop_dispatch" ? readLoopDispatchRequest(item.id, item.meta) : null,
        ackable: item.ackable,
        downstream,
        flagInheritedFrom: item.type === "flag" && typeof item.meta?.flag_inherited_from === "string"
          ? item.meta.flag_inherited_from : undefined,
        link: {
          kind: String(link.kind || "none"),
          label: link.label,
          targetId: link.target_id,
          entryId: link.entry_id,
          // Which readiness check raised the item — the two attribution items and
          // a blocking provider check both arrive as kind:"readiness" and resolve
          // on different surfaces.
          checkId: typeof link.check_id === "string" ? link.check_id : undefined,
          // Review uses this path to open the setting's panel and section.
          path,
          originId: sharing?.originId,
          checkpoints: sharing?.checkpoints,
        },
      };
    });
  }

  /** One card per pending node-edit proposal. These are composed here rather
   *  than derived by the daemon's attention pass: a proposal is a queue row,
   *  not an attention item, and its card is a link into the diff panel. */
  private proposalModels(): InboxItemModel[] {
    const meta = tierMeta(2);
    return this.data.proposals.map((proposal) => {
      const summary = rationaleSummary(proposal.rationale);
      const subject = proposal.subject_label_snapshot || proposal.subject;
      const body = `Proposed by ${proposal.proposer}${proposal.created_at ? ` · ${proposal.created_at}` : ""}`;
      return {
        id: `node_proposal:${proposal.id}`,
        tier: 2,
        tierLabel: meta.label,
        type: "node_proposal",
        icon: "✎",
        accent: meta.accent,
        title: summary ? `${subject} — ${summary}` : subject,
        literalTitle: false,
        body,
        bodySegments: skillTokenSegments(body),
        primaryLabel: "Review diff",
        primaryKind: "navigate",
        inlineResolve: false,
        editToken: null,
        ackable: false,
        downstream: null,
        proposalFlag: proposal.subject_flag ?? undefined,
        flagInheritedFrom: proposal.subject_flag_inherited_from ?? undefined,
        link: { kind: "proposal", proposalId: proposal.id },
      };
    });
  }

  private postInbox(): void {
    // The webview recomputes the badge (it must include the client-injected
    // daemon-down item) and uses its own INBOX_CAP, so only the list is sent.
    this.post("inbox", { items: [...this.inboxModels(), ...this.proposalModels()] });
  }

  private surfaceInboxActionError(itemId: string, message: string, tryUnlistedRow = false): void {
    if (this.hasPanel && (tryUnlistedRow || this.data.attention.some((item) => item.id === itemId))) {
      const deliveryId = ++this.nextInboxErrorDelivery;
      const timeout = setTimeout(
        () => this.finishInboxActionError(deliveryId, false), INBOX_ERROR_RECEIPT_TIMEOUT_MS,
      ).unref();
      this.inboxErrorsInFlight.set(deliveryId, { message, timeout });
      this.post("inbox-action-error", { itemId, message, deliveryId });
    } else {
      void vscode.window.showWarningMessage(message);
    }
  }

  private finishInboxActionError(deliveryId: number, placed: boolean): void {
    const error = this.inboxErrorsInFlight.get(deliveryId);
    if (!error) {
      return;
    }
    this.inboxErrorsInFlight.delete(deliveryId);
    clearTimeout(error.timeout);
    if (!placed) {
      void vscode.window.showWarningMessage(error.message);
    }
  }

  private currentLoopDispatch(itemId: string): LoopDispatchRequest | null {
    const item = this.data.attention.find((row) => row.id === itemId && row.type === "loop_dispatch");
    return item ? readLoopDispatchRequest(itemId, item.meta) : null;
  }

  private pulseModels(): PulseRowModel[] {
    // Autosave runs collapse for display only; the served log stays intact.
    return collapseConfigAutosaveRuns(this.data.changes).map((row) => {
      const cue = attributionCue(row.attribution_status);
      const link: PulseRowModel["link"] =
        row.target_kind === "target" && row.target_id
          ? { kind: "target", targetId: row.target_id }
          : row.node_label_snapshot
            ? { kind: "node", label: row.node_label_snapshot }
            : { kind: "none" };
      const base = {
        id: row.change_id,
        actor: coarseActor(row.actor),
        cue: cue.cue,
        cueTitle: cue.title,
        time: shortTime(row.created_at),
        link,
      };
      if (row.operation === "judgment_run") {
        // A judgment entry. A dispatch's run links nothing of its own and
        // lists what it judged behind its expand control; a judgment no
        // dispatch wrote links its one item.
        const items = row.run_items || [];
        const lone = !row.run_session;
        return {
          ...base,
          link: lone && items[0] ? judgmentItemLink(items[0]) : { kind: "none" },
          category: changeCategory(row),
          key: pulseRowKey(row),
          text: judgmentRunSummary(row),
          judged: lone
            ? undefined
            : items.map((item) => ({ ...judgmentItemLine(item), link: judgmentItemLink(item) })),
        };
      }
      if (row.operation === "cascade") {
        // A collapsed propagation cascade: one entry anchored on the source
        // node, expandable to the affected list — no grouping logic in the view.
        const cat = row.cascade_kind === "flag" || row.cascade_kind === "unflag" ? "flags" : "nodes";
        return {
          ...base,
          category: cat,
          key: cat + ":cascade",
          text: cascadeSummary(row),
          affected: row.cascade_affected || [],
        };
      }
      return {
        ...base,
        category: changeCategory(row),
        key: pulseRowKey(row),
        text: changeSummary(row),
      };
    });
  }

  private postPulse(): void {
    this.post("pulse", {
      rows: this.pulseModels(),
      categories: PULSE_CATEGORIES,
      // The full type vocabulary the popover renders, plus the persistent
      // disabled-type set; visibility is computed client-side.
      taxonomy: PULSE_TAXONOMY,
      disabled: this.disabledTypes(),
      // Current flagged-node count (graph state, not a window count) — the
      // growth chip's flag figure must fall back to zero as flags resolve.
      flaggedCount: this.nodeFlags.size,
    });
  }

  /** Drop error entries for targets the board no longer carries. A deleted
   *  target's refusal has nowhere left to render, so keeping it would only let
   *  it reappear against a recycled id. */
  private pruneTargetErrors(live: readonly TargetRow[]): void {
    if (this.errorsByTargetId.size === 0) {
      return;
    }
    const ids = new Set(live.map((t) => t.id));
    for (const id of [...this.errorsByTargetId.keys()]) {
      if (!ids.has(id)) {
        this.errorsByTargetId.delete(id);
      }
    }
  }

  private targetModels(): { cards: TargetCardModel[]; order: string[]; activeCount: number } {
    const order = reconcileOrder(this.savedOrder(), this.data.targets.map((t) => t.id));
    const ordered = orderTargets(this.data.targets, order);
    // Dependencies resolve by label — the backend stores them as target labels.
    const byLabel = new Map(this.data.targets.map((t) => [t.label, t]));
    const confirmed = confirmedCompletedIds(this.data.targets, this.data.attention);
    const flaggedSet = new Set(this.nodeFlags.keys());
    const cards: TargetCardModel[] = ordered.map((row) => ({
      id: row.id,
      label: row.label,
      type: row.type,
      state: row.state,
      incompleteReport: targetMarksIncompleteReport(row),
      active: row.active,
      deliverables: row.deliverables || [],
      suggestedStages: row.suggested_stages || [],
      stageRows: splitStageRows(row.suggested_stages || []),
      suggestedNodes: row.suggested_nodes || [],
      suggestedArtifacts: row.suggested_artifacts || [],
      oneOffInstructions: row.one_off_instructions || [],
      makePlan: Boolean(row.make_plan_if_none_present),
      dependencyLabels: row.dependencies || [],
      dependencies: targetDepStatus(row, byLabel),
      unmetCount: unmetDependencies(row, byLabel).length,
      flaggedSuggested: flaggedSuggestedNodes(row, flaggedSet),
      suggestedNodeFlags: Object.fromEntries((row.suggested_nodes || []).flatMap((label) => {
        const flags = this.nodeFlags.get(label);
        return flags ? [[label, flags]] : [];
      })),
      confirmed: confirmed.has(row.id),
      pendingEdit: row.pending_edit
        ? {
            fields: row.pending_edit.fields || {},
            proposedAt: row.pending_edit.proposed_at || null,
            editToken: typeof row.pending_edit.edit_token === "string" ? row.pending_edit.edit_token : null,
          }
        : null,
      lastModifiedAt: row.last_modified_at,
      error: this.errorsByTargetId.get(row.id) ?? null,
    }));
    return {
      cards: partitionByGating(cards),
      order,
      activeCount: this.data.targets.filter((t) => t.active).length,
    };
  }

  private postTargets(): void {
    this.pruneTargetErrors(this.data.targets);
    const { message, order } = this.targetsPost();
    // Keep the persisted order pruned/extended so workspaceState never drifts.
    void this.persistOrder(order);
    this.post("targets", message);
  }

  /** The board's post as the held state gives it: what the page is given, and
   *  the card order to persist. Writes nothing. */
  private targetsPost(): { message: Record<string, unknown>; order: string[] } {
    const { cards, order, activeCount } = this.targetModels();
    // Picker option sources: graph-node labels (suggested-node dropdown) and the
    // other targets (dependency dropdown; label shown, id stored).
    const nodeOptions = [...this.nodeLabels];
    const targetOptions = this.data.targets.map((t) => ({ id: t.id, label: t.label }));
    return { message: { cards, activeCount, nodeOptions, targetOptions }, order };
  }

  /** What a `targets` post would give the page now. */
  private targetsMessage(): Record<string, unknown> {
    return this.targetsPost().message;
  }

  // ---- message handling ----------------------------------------------------

  private async resolveConfigEdit(message: Record<string, unknown>): Promise<void> {
    const { itemId, accept, editToken, requestId } = message;
    const fallback = "Could not resolve the proposed change.";
    try {
      if (typeof itemId !== "string" || typeof accept !== "boolean") {
        return;
      }
      const item = this.data.attention.find((row) => row.id === itemId && row.type === "config_pending_edit");
      const key = item?.deep_link?.path;
      if (typeof key !== "string" || !key.length) {
        // The page can still be showing a row the host has stopped listing.
        this.surfaceInboxActionError(itemId, fallback, true);
        return;
      }
      const outcome = await resolveStagedSettings(this.deps.clientProvider, accept, editToken, [key]);
      if (outcome.kind === "not-sent") {
        if (outcome.reason !== "declined") {
          this.surfaceInboxActionError(itemId, fallback);
        }
        return;
      }
      if (outcome.kind === "failed") {
        this.logActionError(outcome.error);
      }
      try {
        await this.reloadAttention();
        this.postInbox();
      } catch (error) {
        this.logActionError(error);
      }
      if (outcome.kind === "refused") {
        this.surfaceInboxActionError(itemId, outcome.errors.join("; ") || fallback);
      } else if (outcome.kind === "failed") {
        this.surfaceInboxActionError(itemId, fallback);
      }
    } finally {
      this.post("config-resolve-ended", typeof requestId === "string" ? { requestId } : {});
    }
  }

  protected async handleMessage(message: any): Promise<void> {
    if (message?.type === "ready") {
      return;
    }
    if (message?.type === "inbox-action-error-placed") {
      if (typeof message.deliveryId === "number") {
        this.finishInboxActionError(message.deliveryId, message.placed === true);
      }
      return;
    }
    if (message?.type === "resolve-config-edit") {
      await this.resolveConfigEdit(message);
      return;
    }
    const client = await this.deps.clientProvider();
    if (!client) {
      return;
    }
    // A target editor smart-field flushed — route it to the target-content patch
    // (list fields split back to arrays). Reply so the field un-sticks; both
    // paths below then reload the board through afterTargetWrite(), so what the
    // user sees after a save is what the store holds.
    if (isSmartFieldSaveRequest(message)) {
      const stage = parseStageFieldId(message.fieldId);
      if (stage) {
        await this.handleStageTextSave(client, stage, message.value);
        return;
      }
      await this.handleSmartFieldSave(client, message);
      return;
    }
    switch (message.type) {
      case "refresh":
        await this.reloadAll();
        return;
      case "show-help": {
        // Resurface the onboarding guidance in the inbox on demand (the Help
        // button). Fetched fresh so it always reflects the current provider and
        // staffing and never depends on load order; single-sourced with the
        // first-run item, and served on the attention envelope so it is
        // available past first-run too.
        try {
          const help = (await client.attention()).next_steps;
          if (help) {
            this.post("help-note", {
              title: help.title,
              titleSegments: skillTokenSegments(help.title),
              body: help.body,
              bodySegments: skillTokenSegments(help.body),
            });
          }
        } catch (error) {
          this.deps.appendLine(`Dashboard: help fetch failed: ${formatError(error)}`);
        }
        return;
      }
      case "open-node":
        await vscode.commands.executeCommand("openphysics.openNodeInspector", String(message.label || ""));
        return;
      case "open-proposal": {
        // Navigation only — Accept and Reject live on the diff panel's card, so
        // the row click never settles a proposal on the user's behalf.
        const proposalId = Number(message.proposalId);
        await vscode.commands.executeCommand(
          "openphysics.openProposalReview",
          Number.isFinite(proposalId) ? proposalId : undefined
        );
        return;
      }
      case "open-guidance":
        await vscode.commands.executeCommand("openphysics.editProjectGuidance", String(message.entryId || ""));
        return;
      case "open-readiness":
        // A blocking check's Resolve: the Settings panel's Readiness group, on
        // the check the item names, where its remedy and its setup action stand.
        await vscode.commands.executeCommand(
          "openphysics.openSettings",
          readinessFocus(typeof message.checkId === "string" ? message.checkId : undefined)
        );
        return;
      case "open-graph":
        await vscode.commands.executeCommand("openphysics.openGraphViewer");
        return;
      case "upgrade-backend":
        // The dashboard's mismatch affordances (the standing inbox row, the
        // strip button) offer the same upgrade as the activation toast, so the
        // press is only good while detect() still reports the mismatch.
        await vscode.commands.executeCommand("openphysics.setupBackend", { onlyIfOutdated: true });
        return;
      case "open-release-notes":
        // The row's Read: the command opens the notes and records them as
        // read, which is what retires the row.
        await vscode.commands.executeCommand(RELEASE_NOTES_COMMAND);
        return;
      case "open-audit":
        await vscode.commands.executeCommand("openphysics.openAuditView");
        return;
      case "open-comms":
        await vscode.commands.executeCommand("openphysics.openCommsBrowser", {
          target_id: String(message.targetId || "") || undefined,
          kind: typeof message.kind === "string" && message.kind ? message.kind : undefined,
        });
        return;
      case "open-attribution":
        await vscode.commands.executeCommand("openphysics.openAttributionResolution");
        return;
      case "open-sharing": {
        // An arrival item opens its origin's history with the checkpoints it
        // lists marked; the strip's entry opens the panel where it stands.
        const originId = typeof message.originId === "string" ? message.originId : "";
        if (!originId) {
          await vscode.commands.executeCommand("openphysics.openSharing");
          return;
        }
        const checkpoints = Array.isArray(message.checkpoints)
          ? message.checkpoints.filter((id: unknown): id is string => typeof id === "string")
          : [];
        await vscode.commands.executeCommand("openphysics.openSharing", { originId, checkpoints });
        return;
      }
      case "recheck-attention": {
        // A fetch of the list is the whole recheck: the daemon keys its inbox
        // cache on the identity of the file the approval lands in, and re-reads
        // the behavioral verdict whenever this row is the one standing. A row
        // still there afterwards is the answer, and says so where it was asked.
        const itemId = String(message.itemId || "");
        await this.reloadAttention();
        this.postInbox();
        if (this.data.attention.some((item) => item.id === itemId)) {
          this.post("inbox-action-error", {
            itemId,
            message:
              "Still no approval on record. Approve the OpenPhysics hooks in "
              + "your assistant's settings, then recheck.",
          });
        }
        return;
      }
      case "open-settings": {
        // Each page scrolls to the setting it owns. Settings also uses the
        // original path to find the section or capability card.
        const path = typeof message.path === "string" ? message.path : undefined;
        const name = path === undefined ? undefined : settingNameOf(path);
        if (name !== undefined && isProjectPagePath(name)) {
          await vscode.commands.executeCommand("openphysics.openProject", name);
        } else {
          await vscode.commands.executeCommand("openphysics.openSettings", path);
        }
        return;
      }
      case "bless-dispatch": {
        const itemId = message.itemId;
        if (typeof itemId !== "string" || this.dispatchesInFlight.has(itemId)) {
          return;
        }
        const request = this.currentLoopDispatch(itemId);
        if (!request || !sameJson(request, readLoopDispatchRequest(itemId, message.request))) {
          this.postInbox();
          return;
        }
        this.dispatchesInFlight.add(itemId);
        try {
          const target = this.data.targets.find((row) => row.id === request.target_id);
          const label = target?.label ?? request.target_id;
          const question = `Change the review loop on revision ${request.revision} of "${label}" by allowing a dispatch to "${request.role_set}"?`;
          const consequence = request.retires.length
            ? ` If the brief for this dispatch is written, it will retire ${request.retires.join(", ")}.`
            : "";
          const confirm = await vscode.window.showWarningMessage(
            question + consequence,
            { modal: true },
            ALLOW_DISPATCH_LABEL
          );
          if (confirm !== ALLOW_DISPATCH_LABEL) {
            return;
          }
          if (!sameJson(request, this.currentLoopDispatch(itemId))) {
            this.postInbox();
            return;
          }
          const result = await client.blessDispatch(request.target_id, request.refusal_id);
          await this.reloadAttention();
          this.postInbox();
          if (result.ok === false) {
            const text = targetErrorText(result.errors) || "Could not allow the dispatch.";
            this.surfaceInboxActionError(itemId, text);
          }
        } finally {
          this.dispatchesInFlight.delete(itemId);
        }
        return;
      }
      case "ack-attention": {
        const itemId = String(message.itemId || "");
        if (!itemId) {
          return;
        }
        if (itemId === RELEASE_NOTES_ITEM_ID) {
          // Frontend-composed: the daemon's ack-set never held it. Recording
          // the shipped version as read — the same version a read records —
          // is what dismisses the row.
          await markReleaseNotesSeen(
            this.deps.context,
            shippedReleaseVersion(this.deps.getBackendVersionState())
          );
          this.postInbox();
          return;
        }
        await client.ackAttentionItem(itemId, Boolean(message.unack));
        await this.reloadAttention();
        this.postInbox();
        // a confirmed/blocked gate also changes the board's Done partition
        this.postTargets();
        return;
      }
      case "target-create": {
        // Add an empty draft with a placeholder label (the backend requires a
        // non-empty label) — draft so it is not a dispatchable-looking empty
        // ready target. The webview opens it expanded for immediate editing.
        const created = await client.postTargetCreate({ label: "New target", state: "draft" });
        const newId = created?.target?.id;
        await this.afterTargetWrite();
        if (newId) {
          this.post("expand-new", { id: newId });
        }
        return;
      }
      case "target-update": {
        const targetId = String(message.targetId || "");
        const payload = isRecord(message.payload) ? message.payload : {};
        if (!targetId) {
          return;
        }
        await this.cardWrite(client, targetId, payload);
        return;
      }
      case "target-artifact-pick": {
        // Host-owned file picker for suggested_artifacts (only the host may call
        // showOpenDialog). Workspace files only — out-of-workspace paths are
        // skipped with a warning (onboard external files first). Chosen relative
        // paths merge with the list the webview already holds.
        const targetId = String(message.targetId || "");
        if (!targetId) {
          return;
        }
        const current = Array.isArray(message.current)
          ? message.current.map((v: unknown) => String(v).trim()).filter(Boolean)
          : [];
        const picked = await vscode.window.showOpenDialog({
          canSelectFiles: true,
          canSelectMany: true,
          openLabel: "Add as artifacts",
          title: "Select workspace files to reference as target artifacts",
          defaultUri: vscode.workspace.workspaceFolders?.[0]?.uri,
        });
        if (!picked || !picked.length) {
          return;
        }
        const merged = current.slice();
        for (const uri of picked) {
          if (!vscode.workspace.getWorkspaceFolder(uri)) {
            vscode.window.showWarningMessage(
              `Skipped "${uri.fsPath}": target artifacts must live inside the workspace (onboard external files first).`
            );
            continue;
          }
          const rel = vscode.workspace.asRelativePath(uri, false);
          if (merged.indexOf(rel) < 0) {
            merged.push(rel);
          }
        }
        await this.cardWrite(client, targetId, { suggested_artifacts: merged });
        return;
      }
      case "target-list-save": {
        // The node/dependency dropdowns post the full chosen list (dependencies
        // as target labels — the backend resolves and stores them by label).
        const targetId = String(message.targetId || "");
        const field = String(message.field || "");
        if (!targetId || (field !== "suggested_nodes" && field !== "dependencies" && field !== "suggested_artifacts")) {
          return;
        }
        const values = Array.isArray(message.values)
          ? message.values.map((v: unknown) => String(v).trim()).filter(Boolean)
          : [];
        // A backend rejection (e.g. an unknown dependency label) leaves state
        // unchanged; cardWrite surfaces it by the card instead of silently
        // reverting the optimistic edit.
        await this.cardWrite(client, targetId, { [field]: values });
        return;
      }
      case "target-active": {
        const targetId = String(message.targetId || "");
        if (!targetId) {
          return;
        }
        // A domain rejection arrives as {ok:false} at HTTP 200 (nothing thrown),
        // so without this the checkbox just snaps back on the refresh with no
        // word of why.
        const result = await client.setTargetActive(targetId, Boolean(message.active));
        if (result && result.ok === false) {
          this.errorsByTargetId.set(
            targetId,
            targetErrorText(result.errors) || "Could not change the active flag.",
          );
        } else {
          this.errorsByTargetId.delete(targetId);
        }
        await this.afterTargetWrite();
        return;
      }
      case "target-transition": {
        const targetId = String(message.targetId || "");
        const toState = String(message.toState || "");
        if (!targetId || !toState) {
          return;
        }
        const target = this.data.targets.find((t) => t.id === targetId);
        // Accept (draft → ready) readies + focuses the target; refuse an
        // incomplete draft inline — red text at each offending field's status
        // line plus a summary by the button — instead of a corner toast. The
        // backend deliverables gate stays the authority (backstop below).
        if (toState === "ready" && target && target.state === "draft") {
          const issues = validateTargetReady(target, this.data.targets);
          if (issues) {
            for (const fieldError of issues.fieldErrors) {
              const reply = smartFieldError(
                `target:${targetId}:${fieldError.field}`,
                fieldError.message
              );
              this.post(reply.type, reply.payload);
            }
            this.errorsByTargetId.set(targetId, issues.summary);
            this.postTargets();
            return;
          }
        }
        const result = await client.transitionTarget(targetId, toState);
        if (result && result.ok === false) {
          // A backstop rejection (e.g. deliverables cleared between load and
          // click): surface it by the button, not a toast. Stored state is
          // unchanged, so only the board is re-posted.
          this.errorsByTargetId.set(
            targetId,
            targetErrorText(result.errors) || "Could not move target",
          );
          this.postTargets();
          return;
        }
        this.errorsByTargetId.delete(targetId);
        await this.afterTargetWrite();
        this.surfaceRevisionWarning(result);
        return;
      }
      case "target-resume": {
        const targetId = String(message.targetId || "");
        if (!targetId) {
          return;
        }
        const target = this.data.targets.find((t) => t.id === targetId);
        const label = target?.label ?? String(message.label || targetId);
        // Continuing and revising differ in what they cost, not in what they do
        // next, so the confirm is where the user is told which one this is.
        const confirm = await vscode.window.showWarningMessage(
          resumeConfirmationMessage(label),
          { modal: true },
          "Resume"
        );
        if (confirm !== "Resume") {
          return;
        }
        const reason = await vscode.window.showInputBox({
          title: `Resume: ${label}`,
          prompt: "What does the resume answer? Recorded with the resumption.",
          placeHolder: "e.g. answered the critic's scoping question; one more review round",
          ignoreFocusOut: true,
          validateInput: (value) =>
            value.trim() ? undefined : "A reason is required — it is the record of this decision.",
        });
        // Escape/dismiss on the reason box aborts the whole action: the reason
        // is the only record that the target was continued deliberately.
        if (reason === undefined || !reason.trim()) {
          return;
        }
        const result = await client.resumeTarget(targetId, reason.trim());
        if (result && result.ok === false) {
          this.errorsByTargetId.set(
            targetId,
            targetErrorText(result.errors) || "Could not resume the target.",
          );
          this.postTargets();
          return;
        }
        this.errorsByTargetId.delete(targetId);
        await this.afterTargetWrite();
        return;
      }
      case "target-accept-blocked": {
        const targetId = String(message.targetId || "");
        if (!targetId) {
          return;
        }
        const target = this.data.targets.find((t) => t.id === targetId);
        const label = target?.label ?? String(message.label || targetId);
        // The contract makes this human-exclusive *because* the human must
        // commit it: agents surface the option, the confirm dialog is the
        // commitment. The reason is recorded on the change_log entry, so it is
        // collected here rather than defaulted.
        const confirm = await vscode.window.showWarningMessage(
          acceptBlockedConfirmationMessage(label),
          { modal: true },
          "Accept blocked"
        );
        if (confirm !== "Accept blocked") {
          return;
        }
        const reason = await vscode.window.showInputBox({
          title: `Accept blocked: ${label}`,
          prompt: "Why is this blocker acceptable? Recorded against the completion.",
          placeHolder: "e.g. the blocked step is a nice-to-have; the deliverable stands without it",
          ignoreFocusOut: true,
          validateInput: (value) =>
            value.trim() ? undefined : "A reason is required — it is the record of this decision.",
        });
        // Escape/dismiss on the reason box aborts the whole action: an accepted
        // blocker with no recorded reason is exactly what the gate exists to
        // prevent.
        if (reason === undefined || !reason.trim()) {
          return;
        }
        const result = await client.acceptBlockedTarget(targetId, reason.trim());
        if (result && result.ok === false) {
          this.errorsByTargetId.set(
            targetId,
            targetErrorText(result.errors) || "Could not accept the blocked result.",
          );
          this.postTargets();
          return;
        }
        this.errorsByTargetId.delete(targetId);
        await this.afterTargetWrite();
        return;
      }
      case "target-complete": {
        const targetId = String(message.targetId || "");
        if (!targetId) {
          return;
        }
        const target = this.data.targets.find((t) => t.id === targetId);
        const label = target?.label ?? String(message.label || targetId);
        // Hand-completion runs no completion gate — the confirm is the gate.
        const confirm = await vscode.window.showWarningMessage(
          handCompleteConfirmationMessage(label),
          { modal: true },
          "Mark completed"
        );
        if (confirm !== "Mark completed") {
          return;
        }
        const result = await client.completeTarget(targetId);
        if (result && result.ok === false) {
          this.errorsByTargetId.set(
            targetId,
            targetErrorText(result.errors) || "Could not complete the target.",
          );
          this.postTargets();
          return;
        }
        this.errorsByTargetId.delete(targetId);
        await this.afterTargetWrite();
        return;
      }
      case "target-pending-edit": {
        const targetId = String(message.targetId || "");
        if (!targetId) {
          return;
        }
        // The token is the one the clicked block was drawn with, passed on as
        // it came: the card's model can already hold a later staging behind a
        // repaint the page held back.
        const result = await client.resolveTargetPendingEdit(
          targetId,
          Boolean(message.accept),
          typeof message.editToken === "string" ? message.editToken : null
        );
        if (result && result.ok === false) {
          this.errorsByTargetId.set(
            targetId,
            targetErrorText(result.errors) || "Could not resolve the pending edit",
          );
          // A refused accept or reject leaves the edit as the engine holds
          // it, which may not be the one drawn: the board is read again.
          await this.afterTargetWrite();
          return;
        }
        this.errorsByTargetId.delete(targetId);
        await this.afterTargetWrite();
        this.surfaceRevisionWarning(result);
        return;
      }
      case "target-delete": {
        const targetId = String(message.targetId || "");
        if (!targetId) {
          return;
        }
        const victim = this.data.targets.find((t) => t.id === targetId);
        const label = victim?.label ?? String(message.label || targetId);
        const dependents = victim ? dependentLabels(victim, this.data.targets) : [];
        // The dry run first: the delete takes the target's abandoned husks and
        // Stages with it, so the confirmation names them. A target the delete
        // would refuse refuses the preview too, and that refusal reaches the
        // card instead of a confirmation the user could not act on.
        const preview = await client.previewTargetDelete(targetId);
        if (preview && preview.ok === false) {
          this.errorsByTargetId.set(
            targetId,
            targetErrorText(preview.errors) || "Could not delete the target.",
          );
          this.postTargets();
          return;
        }
        const confirm = await vscode.window.showWarningMessage(
          deleteConfirmationMessage(label, dependents, preview?.removes),
          { modal: true },
          "Delete"
        );
        if (confirm !== "Delete") {
          return;
        }
        // Absent target / domain refusal comes back as {ok:false} at HTTP 200;
        // without this the card simply stays put after a confirmed delete.
        const result = await client.deleteTarget(targetId);
        if (result && result.ok === false) {
          this.errorsByTargetId.set(
            targetId,
            targetErrorText(result.errors) || "Could not delete the target.",
          );
        } else {
          this.errorsByTargetId.delete(targetId);
        }
        await this.afterTargetWrite();
        return;
      }
      case "reorder": {
        const order = Array.isArray(message.order) ? message.order.map(String) : [];
        await this.persistOrder(order);
        this.postTargets();
        return;
      }
      case "set-pulse-height": {
        // Dashboard-only UI pref (the feed/board splitter), persisted per project
        // like the target order. The webview has already clamped the value.
        const px = Number(message.px);
        if (Number.isFinite(px) && px > 0) {
          await this.deps.context.workspaceState.update(PULSE_HEIGHT_KEY, Math.round(px));
        }
        return;
      }
      case "toggle-pulse-type": {
        const key = String(message.key || "");
        if (!key) {
          return;
        }
        const disabled = new Set(this.disabledTypes());
        if (message.enabled) {
          disabled.delete(key);
        } else {
          disabled.add(key);
        }
        await this.deps.context.globalState.update(PULSE_DISABLED_KEY, [...disabled]);
        // Filtering is client-side; just re-post (no refetch needed).
        this.postPulse();
        return;
      }
      case "copy-dispatch": {
        const text = String(message.text || "");
        if (text) {
          await vscode.env.clipboard.writeText(text);
          vscode.window.showInformationMessage("Dispatch command copied.");
        }
        return;
      }
      case "copy-skill-token": {
        // A chip in an inbox body. The clipboard belongs to the host, so the
        // webview posts the token rather than reaching for `navigator` — and
        // the host re-asserts the token grammar rather than trusting the
        // round trip through webview script.
        const token = String(message.token || "");
        if (/^\$openphysics[A-Za-z0-9_-]*$/.test(token)) {
          await vscode.env.clipboard.writeText(token);
          this.post("skill-token-copied", { token });
        }
        return;
      }
      default:
        return;
    }
  }

  private async afterTargetWrite(): Promise<void> {
    await this.deps.refresh();
    await Promise.all([this.reloadTargets(), this.reloadAttention()]);
    this.postTargets();
    this.postInbox();
  }

  /** Surface a `revision_warning` the daemon attached to a successful target
   *  write. The bump supersedes the prior revision's briefs/reports/(pre)nodes
   *  — in-flight work the user must resolve deliberately — so it must not read
   *  as an ordinary save. Persistent (not auto-dismissing) at the card, plus a
   *  modal-free toast, since the write already succeeded and there is nothing
   *  to retry. No-op on a write that did not bump. */
  private surfaceRevisionWarning(result: TargetEnvelope | undefined): void {
    const warning = result?.target?.revision_warning;
    if (!warning) {
      return;
    }
    const targetId = result?.target?.id;
    if (targetId) {
      // Posted after afterTargetWrite() by every caller, so the re-render (which
      // rebuilds the card with an empty warning span) does not wipe it.
      this.post("target-revision-warning", { targetId, message: warning });
    }
    vscode.window.showWarningMessage(warning);
  }

  /** Clear a target content edit for writing, stopping a live dispatch first
   *  when the edit needs it.
   *
   *  Editing `deliverables` / `suggested_stages` / `one_off_instructions` on an
   *  `inflight` target is refused by the store for every actor — a subagent may
   *  be working the revision. The only thing that may supersede a live dispatch
   *  is declaring it failed, which stops it deliberately. So the user confirms
   *  that trade, and this performs it: the `inflight → ready` revert, and then
   *  the edit applies — bumping onto a fresh revision when the loop already
   *  produced work, and landing in place when it produced none.
   *
   *  Returns `false` when the user cancelled — the caller must not write. */
  private async clearTargetEdit(
    client: NonNullable<Awaited<ReturnType<WorkflowPanelDeps["clientProvider"]>>>,
    targetId: string,
    fields: readonly string[],
  ): Promise<boolean> {
    const target = this.data.targets.find((t) => t.id === targetId);
    const state = target?.state;
    if (
      !fields.some((field) =>
        editRequiresLoopSupersede(state, field, target?.dispatch_in_motion),
      )
    ) {
      return true;
    }
    const label = target?.label ?? targetId;
    const confirm = await vscode.window.showWarningMessage(
      supersedeLoopConfirmationMessage(label, String(state)),
      { modal: true },
      "Supersede loop & edit",
    );
    if (confirm !== "Supersede loop & edit") {
      return false;
    }
    const reverted = await client.transitionTarget(targetId, "ready");
    if (reverted && reverted.ok === false) {
      this.errorsByTargetId.set(
        targetId,
        targetErrorText(reverted.errors) || "Could not stop the target's loop.",
      );
      this.postTargets();
      return false;
    }
    return true;
  }

  /** Persist a card-level target content patch, surfacing a backend rejection at
   *  the card instead of silently reverting the optimistic edit. A 400-class
   *  rejection returns `{ok:false}` (parsed); a thrown transport/other error
   *  (e.g. a 409) is caught and surfaced the same way. Always refreshes so the
   *  board matches stored state, and the refusal is recorded before that refresh
   *  so the board it re-posts already carries it. */
  private async cardWrite(
    client: NonNullable<Awaited<ReturnType<WorkflowPanelDeps["clientProvider"]>>>,
    targetId: string,
    payload: Record<string, unknown>,
  ): Promise<void> {
    if (!(await this.clearTargetEdit(client, targetId, Object.keys(payload)))) {
      // Cancelled: refresh so the card drops the optimistic edit it is showing.
      await this.afterTargetWrite();
      return;
    }
    let errorMessage: string | null = null;
    let written: TargetEnvelope | undefined;
    try {
      const result = await client.postTargetUpdate(targetId, payload);
      if (result && result.ok === false) {
        errorMessage = targetErrorText(result.errors) || "Could not save the change.";
      } else {
        written = result;
      }
    } catch (error) {
      this.deps.appendLine(`Dashboard: target write failed: ${formatError(error)}`);
      errorMessage = formatError(error);
    }
    if (errorMessage !== null) {
      this.errorsByTargetId.set(targetId, errorMessage);
    } else {
      this.errorsByTargetId.delete(targetId);
    }
    await this.afterTargetWrite();
    this.surfaceRevisionWarning(written);
  }

  /** Apply an in-place edit to the ordered suggested Stages and persist the
   *  canonical `suggested_stages` field from the SSE-fresh target copy. */
  private async writeStageChange(
    client: NonNullable<Awaited<ReturnType<WorkflowPanelDeps["clientProvider"]>>>,
    targetId: string,
    mutate: (rows: string[]) => void,
  ): Promise<TargetEnvelope> {
    const target = this.data.targets.find((t) => t.id === targetId);
    const rows = splitStageRows(target?.suggested_stages || []);
    mutate(rows);
    const suggestedStages = rows.map((row) => String(row).trim()).filter(Boolean);
    return client.postTargetUpdate(targetId, {
      suggested_stages: suggestedStages,
    });
  }

  private async handleStageTextSave(
    client: NonNullable<Awaited<ReturnType<WorkflowPanelDeps["clientProvider"]>>>,
    stage: { targetId: string; index: number },
    value: string,
  ): Promise<void> {
    const text = String(value ?? "");
    const fieldId = `stage:${stage.targetId}:${stage.index}`;
    if (!(await this.clearTargetEdit(client, stage.targetId, ["suggested_stages"]))) {
      // Cancelled: reset the field to stored state rather than leaving the
      // typed-but-unsaved text looking saved.
      await this.afterTargetWrite();
      const reply = smartFieldSaved(fieldId, null);
      this.post(reply.type, reply.payload);
      return;
    }
    let result: TargetEnvelope;
    try {
      result = await this.writeStageChange(client, stage.targetId, (rows) => {
        if (stage.index < rows.length) {
          rows[stage.index] = text;
        } else if (text.trim()) {
          rows.push(text);
        }
      });
    } catch (error) {
      this.deps.appendLine(`Dashboard: Stage save failed: ${formatError(error)}`);
      const reply = smartFieldError(fieldId, formatError(error));
      this.post(reply.type, reply.payload);
      return;
    }
    // A rejection surfaces at the Stage field, not as a saved edit. Refresh first
    // (resets the optimistic edit to stored state), then post the field error so
    // the re-render/re-mount does not wipe it.
    if (result && result.ok === false) {
      await this.afterTargetWrite();
      const reply = smartFieldError(
        fieldId,
        targetErrorText(result.errors) || "Could not save the Stage.",
      );
      this.post(reply.type, reply.payload);
      return;
    }
    // Clear the Stage field's "Saving…", then reload the board off the store.
    const reply = smartFieldSaved(fieldId, null);
    this.post(reply.type, reply.payload);
    await this.afterTargetWrite();
    this.surfaceRevisionWarning(result);
  }

  /** Persist a target editor smart-field flush (fieldId `target:<id>:<field>`). */
  private async handleSmartFieldSave(
    client: NonNullable<Awaited<ReturnType<WorkflowPanelDeps["clientProvider"]>>>,
    message: { fieldId: string; value: string }
  ): Promise<void> {
    const parsed = parseTargetFieldId(message.fieldId);
    if (!parsed) {
      return;
    }
    const value = coerceTargetFieldValue(parsed.field, message.value);
    if (!(await this.clearTargetEdit(client, parsed.targetId, [parsed.field]))) {
      // Cancelled: refresh so the field falls back to stored state rather than
      // sitting there looking saved.
      await this.deps.refresh();
      const reply = smartFieldSaved(message.fieldId, null);
      this.post(reply.type, reply.payload);
      return;
    }
    try {
      const result = await client.postTargetUpdate(parsed.targetId, { [parsed.field]: value });
      // A 400-class rejection returns {ok:false} (not thrown); surface it at the
      // field so the edit doesn't silently un-stick as if it saved.
      if (result && result.ok === false) {
        const reply = smartFieldError(
          message.fieldId,
          targetErrorText(result.errors) || "Could not save the change.",
        );
        this.post(reply.type, reply.payload);
        return;
      }
      const reply = smartFieldSaved(message.fieldId, null);
      this.post(reply.type, reply.payload);
      // Reply first so the field unsticks, then reload the board off the store:
      // the write is only visible to the user once the cached rows are replaced.
      await this.afterTargetWrite();
      // The substantive-content fields (deliverables / steps / one-off
      // instructions) flush through here, so this is the path that most often
      // carries a revision bump.
      this.surfaceRevisionWarning(result);
    } catch (error) {
      const text = error instanceof Error ? error.message : String(error);
      this.deps.appendLine(`Dashboard: target field save failed: ${text}`);
      const reply = smartFieldError(message.fieldId, text);
      this.post(reply.type, reply.payload);
    }
  }
}

function formatError(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** "HH:MM" in the viewer's local time from an ISO timestamp, for the pulse's
 *  terse time column. The webview escapes this value at render (esc), so it stays
 *  raw plain text here. Falls back to the raw wall-clock slice if the timestamp
 *  does not parse. */
function shortTime(iso: string | null | undefined): string {
  if (!iso) {
    return "";
  }
  const date = new Date(iso);
  if (!Number.isNaN(date.getTime())) {
    const hh = String(date.getHours()).padStart(2, "0");
    const mm = String(date.getMinutes()).padStart(2, "0");
    return `${hh}:${mm}`;
  }
  const match = /T(\d{2}:\d{2})/.exec(iso);
  return match ? match[1] : iso;
}

function dashboardHtml(
  assets: SmartFieldKatexAssets,
  smartFieldSrc: string,
  webview: vscode.Webview
): string {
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
    ${keyedListStyles()}
    ${smartFieldStyles()}
    .strip { display: flex; gap: 16px; align-items: center; padding: 6px 12px; border-bottom: 1px solid var(--vscode-panel-border); font-size: 0.9em; }
    .strip .grow { flex: 1; }
    .strip .dot { display: inline-block; width: 9px; height: 9px; border-radius: 50%; margin-right: 5px; vertical-align: middle; }
    .dot.up { background: var(--vscode-testing-iconPassed, var(--vscode-charts-green)); }
    .dot.down { background: var(--vscode-editorError-foreground); }
    .dot.idle { background: var(--vscode-descriptionForeground); }
    .banner { background: var(--vscode-inputValidation-errorBackground, rgba(255,0,0,0.1)); border: 1px solid var(--vscode-editorError-foreground); color: var(--vscode-foreground); padding: 6px 12px; }
    .banner[hidden] { display: none; }
    .bounded { max-height: 38vh; overflow: auto; }
    .resize-handle { height: 7px; cursor: ns-resize; display: flex; align-items: center; justify-content: center; border-bottom: 1px solid var(--vscode-panel-border); }
    .resize-handle::before { content: ''; width: 40px; height: 3px; border-radius: 2px; background: var(--vscode-panel-border); }
    .resize-handle:hover::before { background: var(--vscode-focusBorder); }
    body.row-resizing { cursor: ns-resize; user-select: none; }
    .region { padding: 8px 12px; border-bottom: 1px solid var(--vscode-panel-border); }
    .region h3 { display: flex; align-items: center; gap: 8px; margin: 0 0 6px; }
    /* Header-embedded actions stay body-scale — they ride in the h3 for layout,
       not for emphasis. */
    .region h3 .linklike { font-size: 12px; font-weight: 400; }
    .count-badge { display: inline-flex; align-items: center; justify-content: center; min-width: 18px; height: 18px; padding: 0 5px; border-radius: 999px; font-size: 0.78em; color: var(--vscode-editor-background); }
    /* The explicit display above overrides the [hidden] UA rule, so restore it. */
    .count-badge[hidden] { display: none; }
    .count-badge.tier-1 { background: var(--vscode-editorError-foreground); }
    .count-badge.tier-2 { background: var(--vscode-editorWarning-foreground); }
    .count-badge.tier-3 { background: var(--vscode-charts-purple, var(--vscode-editorWarning-foreground)); }
    .count-badge.tier-4 { background: var(--vscode-descriptionForeground); }
    .tier-divider { font-size: 0.72em; text-transform: uppercase; letter-spacing: 0.06em; color: var(--vscode-descriptionForeground); margin: 6px 0 2px; }
    .inbox-row, .pulse-row { display: flex; align-items: center; gap: 8px; padding: 3px 0; border-left: 3px solid transparent; padding-left: 8px; }
    .inbox-row .summary, .pulse-row .summary { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .inbox-row .icon { width: 16px; text-align: center; }
    .inbox-row .ds { color: var(--vscode-descriptionForeground); font-size: 0.82em; }
    .inbox-caret { width: 12px; flex: none; text-align: center; cursor: pointer; user-select: none; color: var(--vscode-descriptionForeground); }
    .inbox-detail { margin: 2px 0 8px 32px; padding: 6px 10px; border-left: 2px solid var(--vscode-panel-border); color: var(--vscode-descriptionForeground); font-size: 0.92em; line-height: 1.45; white-space: pre-wrap; }
    .inbox-row .inbox-error { color: var(--vscode-errorForeground); font-size: 0.82em; }
    .inbox-row .inbox-error:empty { display: none; }
    /* A skill invocation named in a body is typed in the agent chat, so it wears
       code styling and copies on click rather than pretending to be a link. */
    .skill-chip { font-family: var(--vscode-editor-font-family, monospace); font-size: 0.94em; color: var(--vscode-textPreformat-foreground, var(--vscode-foreground)); background: var(--vscode-textCodeBlock-background); border: 1px solid var(--vscode-panel-border); border-radius: 3px; padding: 0 5px; cursor: pointer; }
    .skill-chip:hover { border-color: var(--vscode-focusBorder); }
    .skill-chip.copied::after { content: ' ✓ copied'; color: var(--vscode-descriptionForeground); }
    .skill-token { font-family: var(--vscode-editor-font-family, monospace); font-size: 0.94em; color: var(--vscode-textPreformat-foreground, var(--vscode-foreground)); }
    .linklike { font: inherit; color: var(--vscode-textLink-foreground); cursor: pointer; background: none; border: none; padding: 0; text-align: left; }
    .linklike:hover { text-decoration: underline; }
    /* Feed text reads as content, not chrome: summaries wear the foreground
       colour and show their link nature on hover; explicit action buttons and
       drill-down chips keep the link colour. */
    .inbox-row .summary, .pulse-row .summary { color: var(--vscode-foreground); }
    .inbox-row .summary.linklike:hover, .pulse-row .summary.linklike:hover { color: var(--vscode-textLink-foreground); }
    .more { margin-top: 4px; }
    .pulse-row .hide-type { opacity: 0; background: none; border: none; color: var(--vscode-descriptionForeground); cursor: pointer; padding: 0; width: 14px; text-align: center; line-height: 1; flex: none; }
    .pulse-row:hover .hide-type { opacity: 0.55; }
    .pulse-row .hide-type:hover { opacity: 1; color: var(--vscode-errorForeground); }
    .pulse-row .time { color: var(--vscode-descriptionForeground); font-variant-numeric: tabular-nums; font-size: 0.82em; min-width: 36px; flex: none; }
    /* Fixed-width actor chip so the columns to its right line up across rows. */
    .pulse-row .actor { display: inline-block; box-sizing: border-box; min-width: 52px; text-align: center; font-size: 0.78em; padding: 0 5px; border-radius: 3px; background: var(--vscode-badge-background); color: var(--vscode-badge-foreground); flex: none; }
    .pulse-row .actor.human { background: var(--vscode-charts-blue, var(--vscode-badge-background)); color: var(--vscode-editor-background); }
    .pulse-row .actor.agent { background: var(--vscode-charts-green, var(--vscode-badge-background)); color: var(--vscode-editor-background); }
    .pulse-row .cue { color: var(--vscode-descriptionForeground); cursor: help; flex: none; }
    .pulse-row .cascade-toggle { opacity: 0.6; background: none; border: none; color: var(--vscode-descriptionForeground); cursor: pointer; padding: 0 2px; flex: none; font-size: 0.9em; }
    .pulse-row .cascade-toggle:hover { opacity: 1; }
    /* Cascade rows: the summary hugs its content so the trailing caret sits at
       the sentence end; the spacer soaks up the stretch instead. */
    .pulse-row.cascade .summary { flex: 0 1 auto; min-width: 0; }
    .pulse-row .spacer { flex: 1; }
    .cascade-affected { display: flex; flex-wrap: wrap; gap: 4px 8px; padding: 1px 0 5px 96px; }
    .cascade-affected .cascade-node { background: none; border: none; padding: 0; color: var(--vscode-textLink-foreground); cursor: pointer; font-size: 0.85em; }
    .cascade-affected .cascade-node:hover { text-decoration: underline; }
    .judged-items { display: flex; flex-direction: column; gap: 1px; padding: 1px 0 5px 96px; font-size: 0.85em; }
    .judged-items .judged-link { background: none; border: none; padding: 0; color: var(--vscode-textLink-foreground); cursor: pointer; font: inherit; }
    .judged-items .judged-link:hover { text-decoration: underline; }
    .catbar { display: flex; gap: 4px; align-items: center; flex-wrap: wrap; margin-bottom: 4px; }
    .cattoggle { cursor: pointer; padding: 1px 7px; border-radius: 999px; border: 1px solid var(--vscode-panel-border); background: transparent; color: var(--vscode-foreground); font-size: 0.82em; user-select: none; }
    .cattoggle.off { opacity: 0.4; }
    .cattoggle.solo { outline: 1px solid var(--vscode-focusBorder); }
    .popover { border: 1px solid var(--vscode-panel-border); background: var(--vscode-editorWidget-background, var(--vscode-sideBar-background)); padding: 8px; border-radius: 4px; margin-top: 4px; }
    .popover .cat { margin-bottom: 6px; }
    .popover .cat b { font-size: 0.8em; text-transform: uppercase; letter-spacing: 0.04em; color: var(--vscode-descriptionForeground); }
    .popover label { display: inline-flex; align-items: center; gap: 4px; margin-right: 10px; font-size: 0.85em; }
    .board-header { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
    .dispatch { color: var(--vscode-descriptionForeground); font-size: 0.86em; }
    .dispatch code { background: var(--vscode-textCodeBlock-background); padding: 1px 5px; border-radius: 3px; }
    ${targetEditorStyles()}
    .popover .op-row { display: flex; flex-wrap: wrap; gap: 4px 12px; margin-top: 2px; }
    .done-head { cursor: pointer; color: var(--vscode-descriptionForeground); margin-top: 8px; user-select: none; }
    .empty { color: var(--vscode-descriptionForeground); font-style: italic; }
    .drop-before { box-shadow: inset 0 2px 0 var(--vscode-focusBorder); }
    .drop-after { box-shadow: inset 0 -2px 0 var(--vscode-focusBorder); }
    /* Column captions over the board. The 15px left inset mirrors the card
       chrome (1px border + 4px accent + 10px body padding) and the fixed cell
       widths match the row rules below, so each caption sits over its column. */
    .board-cols { display: flex; align-items: center; gap: 8px; padding: 0 10px 0 15px; color: var(--vscode-descriptionForeground); font-size: 0.8em; }
    .board-cols:empty { display: none; }
    .board-cols .col-grip { width: 14px; flex: none; }
    .board-cols .col-active, .collapsed-row .active-cell { width: 42px; flex: none; text-align: center; }
    .board-cols .col-active { cursor: help; }
    .board-cols .col-target { flex: 1; min-width: 0; }
    #board .collapsed-row .grip, #doneSection .collapsed-row .grip { width: 14px; flex: none; text-align: center; }
  </style>
</head>
<body>
  <div class="strip">
    <span id="daemonState" title="Whether the OpenPhysics engine behind this project is running and reachable"><span class="dot down"></span>connecting…</span>
    <span id="agentState" class="muted" title="Lights up while an agent is actively working. The agent's role appears once it checks in."><span class="dot idle"></span>agent: —</span>
    <span class="grow"></span>
    <button class="linklike" id="sharingBtn" title="Origins and their checkpoints">Sharing</button>
    <button class="linklike" id="helpBtn" title="Show the getting-started guide again">? Help</button>
    <button class="linklike" id="upgradeBtn" title="A backend update is available — review and install it" hidden>⬆ Upgrade backend</button>
    <span id="graphGrowth" class="linklike" title="Open the graph viewer" hidden></span>
  </div>
  <div id="banner" class="banner" hidden>The OpenPhysics engine isn't responding — actions are paused until it reconnects.</div>

  <div class="region">
    <h3>Attention <span id="inboxBadge" class="count-badge" hidden>0</span></h3>
    <div id="inboxEmpty" class="empty" hidden>Nothing needs you right now.</div>
    <div id="inbox"></div>
  </div>

  <div class="region">
    <h3>Activity <button class="linklike" id="pulseFilterBtn" title="Choose which event types the feed shows">filter ▾</button> <button class="linklike" id="pulseSeeAll" title="Open the full Activity Log">see all →</button></h3>
    <div id="catbar" class="catbar"></div>
    <div id="pulsePopover" class="popover" hidden></div>
    <div id="pulseEmpty" class="empty" hidden>No activity yet — changes show here as you and your agents work.</div>
    <div id="pulse" class="bounded"></div>
  </div>
  <div class="resize-handle" id="pulseResize" title="Drag to resize the activity feed"></div>

  <div class="region" style="border-bottom:none">
    <div class="board-header">
      <h3 style="margin:0">Targets</h3>
      <label class="muted"><input type="checkbox" id="activeOnly" /> active only</label>
      <span id="dispatch" class="dispatch"></span>
      <span style="flex:1"></span>
      <button id="addTarget" class="secondary" title="Add a new draft target">+ Add target</button>
    </div>
    <div id="boardHead" class="board-cols"></div>
    <div id="board"></div>
    <div id="doneSection"></div>
  </div>

  <script nonce="${token}" src="${assets.scriptSrc}"></script>
  <script nonce="${token}" src="${smartFieldSrc}"></script>
  <script nonce="${token}">${keyedListClientScript()}</script>
  <script nonce="${token}">
    const vscode = acquireVsCodeApi();
    OPSmartField.init(vscode);
    const TARGET_TYPES = ${JSON.stringify([...TARGET_TYPE_MEMBERS])};
    const INBOX_CAP = ${INBOX_INLINE_CAP};
    const ALLOW_DISPATCH_LABEL = ${JSON.stringify(ALLOW_DISPATCH_LABEL)};
    const DAEMON_DOWN_MS = 8000;
    // Pretty labels for the raw backend phase token and the actor enum (display
    // only; the underlying values stay the vocab members).
    const ACTOR_LABELS = { human: 'user', agent: 'agent', system: 'system' };
    // The target editor fields rendered as smart-fields (TeX render-on-blur for
    // prose; plain for id lists). 'primary' fields show directly in the expand;
    // the rest live behind the card's "More fields" sub-disclosure. Shared with
    // the wizard via TARGET_FIELD_SPECS so the two surfaces never drift.
    const TARGET_FIELDS = ${JSON.stringify(TARGET_FIELD_SPECS)};
    const ACTIVE_HOVER = ${JSON.stringify(TARGET_ACTIVE_HOVER)};
    const STATE_HOVERS = ${JSON.stringify(TARGET_STATE_HOVERS)};
    const INCOMPLETE_REPORT_LABEL = ${JSON.stringify(TARGET_INCOMPLETE_REPORT_LABEL)};
    const INCOMPLETE_REPORT_HOVER = ${JSON.stringify(TARGET_INCOMPLETE_REPORT_HOVER)};
    const TYPE_HOVERS = ${JSON.stringify(TARGET_TYPE_HOVERS)};

    let inbox = { items: [] };
    const pageId = crypto.getRandomValues(new Uint32Array(4)).join('-');
    let requestSequence = 0;
    let resolveRequest;
    let pulse = { rows: [], categories: [], taxonomy: [], disabled: [], flaggedCount: 0 };
    let board = { cards: [], activeCount: 0 };
    let status = { connected: false, skillPrefix: '' };

    // view-only state (persisted bits — ordering + the type filter — go through
    // the host): expanded cards, the per-card "more" sub-disclosure, ephemeral
    // category mask, solo, etc.
    const expanded = {};
    const moreOpen = {};
    // Per-card revision-bump warnings from the last target write. Sticky across
    // re-renders (the superseded work outlives one repaint) and cleared only by
    // the user's dismiss.
    const revisionWarnings = {};
    // Per-card errors this webview raised itself, overlaying the card model's
    // own error field until the next posted board answers for that card.
    const localTargetErrors = {};
    let focusAfterMount = null;
    // Per-tier "N more →" disclosure (keyed by tier number): overflow in one
    // tier never folds the other tiers' items away.
    const inboxTierExpanded = {};
    // Per-inbox-item detail disclosure (keyed by item id), distinct from
    // inboxTierExpanded above (a tier's "N more →" show-all).
    const inboxItemExpanded = {};
    let activeOnly = false;
    let doneOpen = false;
    let popoverOpen = false;
    const hiddenCats = {};
    const pulseExpanded = {};
    const JUDGED_TITLE = ${JSON.stringify(JUDGMENT_RUN_EXPAND_TITLE)};
    let solo = null;
    const downMessage = document.getElementById('banner').textContent;
    let lastAlive = Date.now();
    let daemonDown = false;
    // Onboarding note resurfaced by the Help button — a client-side sticky inbox
    // item, dismissed locally (never touches the durable ack-set).
    let helpNote = null;
    let dragId = null;

    function esc(v) { return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) { return { '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c]; }); }
    ${HUMANIZE_LABEL_SCRIPT}

    window.addEventListener('message', function (event) {
      const m = event.data;
      if (OPSmartField.applyMessage(m)) { return; }
      if (m.type === 'alive') {
        lastAlive = Date.now();
        if (daemonDown) { daemonDown = false; renderAll(); vscode.postMessage({ type: 'refresh' }); }
        return;
      }
      if (m.type === 'status') { status = m; renderStrip(); renderDispatch(); return; }
      if (m.type === 'inbox') { inbox = m; anchorBoard(renderInbox); return; }
      if (m.type === 'config-resolve-ended' && resolveRequest && m.requestId === resolveRequest.requestId) {
        resolveRequest = undefined;
        updateResolveButtons();
        return;
      }
      if (m.type === 'pulse') { pulse = m; anchorBoard(renderPulse); return; }
      if (m.type === 'targets') { board = m; adoptTargetErrors(); renderBoard(); return; }
      if (m.type === 'focus-target') { focusTarget(m.id); return; }
      if (m.type === 'expand-new') {
        // A new draft is inactive, so clear the active-only filter or it would be
        // hidden the instant it is created (and never mount/focus).
        if (activeOnly) { activeOnly = false; const ao = document.getElementById('activeOnly'); if (ao) { ao.checked = false; } }
        expanded[m.id] = true; moreOpen[m.id] = false; focusAfterMount = 'target:' + m.id + ':label'; renderBoard(); return;
      }
      if (m.type === 'pulse-height') { applyPulseHeight(m.px); return; }
      if (m.type === 'target-revision-warning') {
        // Sticky, unlike the by-the-button errors: the bump superseded
        // in-flight work the user has to go resolve, so it survives the SSE
        // re-renders until they dismiss it. Expand the card so it is not
        // announced behind a collapsed row.
        revisionWarnings[m.targetId] = m.message;
        expanded[m.targetId] = true;
        renderBoard();
        return;
      }
      if (m.type === 'help-note') { helpNote = { title: m.title, titleSegments: m.titleSegments, body: m.body, bodySegments: m.bodySegments }; inboxItemExpanded['help:next_steps'] = true; inboxTierExpanded[4] = true; renderInbox(); return; }
      if (m.type === 'inbox-action-error') {
        const placed = setInboxError(m.itemId, m.message);
        if (typeof m.deliveryId === 'number') {
          vscode.postMessage({ type: 'inbox-action-error-placed', deliveryId: m.deliveryId, placed: placed });
        }
        return;
      }
      if (m.type === 'skill-token-copied') { flashSkillChip(m.token); return; }
    });

    // A row action the daemon refused (e.g. a proposal resolved from
    // another window first): red text by the buttons, like the target cards'.
    // Posted after the inbox refresh, so the re-render does not wipe it.
    function liveInboxElement(el) {
      return el.isConnected && !el.closest('[data-leaving="1"]');
    }

    function setInboxError(id, msg) {
      const row = Array.from(document.querySelectorAll('#inbox .inbox-row')).find(function (el) {
        return el.getAttribute('data-id') === id && liveInboxElement(el);
      });
      const mount = row && row.querySelector('[data-inbox-error]');
      if (!mount) { return false; }
      mount.textContent = msg || '';
      return true;
    }

    // The chip's own confirmation that the host took the token: no toast, and
    // nothing that outlives the next render.
    function flashSkillChip(token) {
      document.querySelectorAll('#inbox [data-skill-token]').forEach(function (el) {
        if (el.getAttribute('data-skill-token') !== token) { return; }
        el.classList.add('copied');
        setTimeout(function () { el.classList.remove('copied'); }, 1200);
      });
    }

    // The by-the-button error a card shows is the error field on its card
    // model, rendered at template time. These carry what the webview raises —
    // a refusal the host never hears about, and the pre-clear a button press
    // makes while its write is still in flight. The adopt step below runs on
    // every posted board: the host's answer for a card is the one that stands,
    // so a local entry only lives until the write it belongs to comes back.
    function setLocalTargetError(id, msg) { localTargetErrors[id] = msg; renderBoard(); }
    function adoptTargetErrors() {
      (board.cards || []).forEach(function (c) { delete localTargetErrors[c.id]; });
    }
    function targetErrorFor(c) {
      return Object.prototype.hasOwnProperty.call(localTargetErrors, c.id)
        ? localTargetErrors[c.id]
        : (c.error || '');
    }

    function applyPulseHeight(px) {
      if (!px || px <= 0) { return; }
      const p = document.getElementById('pulse');
      p.style.height = px + 'px';
      p.style.maxHeight = 'none';
    }

    function renderAll() { renderStrip(); renderInbox(); renderPulse(); renderBoard(); }

    // A streaming update above the board (inbox item lands, pulse grows) must
    // not bounce a card the user is reading: re-render, then scroll by however
    // much the board's top moved. Skipped at the very top of the page — there
    // the strip/inbox are the focus and the natural anchor is the top itself.
    // Interactive re-renders (expanding an item) stay unanchored on purpose.
    function anchorBoard(render) {
      const board = document.getElementById('board');
      if (!board || window.scrollY <= 0) { render(); return; }
      const before = board.getBoundingClientRect().top;
      render();
      const delta = board.getBoundingClientRect().top - before;
      if (delta) { window.scrollBy(0, delta); }
    }

    // ---- status strip ----
    function renderStrip() {
      const live = status.connected && !daemonDown;
      const ds = document.getElementById('daemonState');
      ds.innerHTML = '<span class="dot ' + (live ? 'up' : 'down') + '"></span>' + (live ? 'engine up' : 'engine down');
      const banner = document.getElementById('banner');
      banner.hidden = live;
      banner.textContent = status.lastError || downMessage;
      const ag = (status && status.agents) || { running: false, labels: [] };
      const agEl = document.getElementById('agentState');
      if (agEl) {
        agEl.className = ag.running ? '' : 'muted';
        agEl.innerHTML = '<span class="dot ' + (ag.running ? 'up' : 'idle') + '"></span>agent: ' + (ag.running ? esc(ag.labels.join(', ')) : '—');
      }
      const up = document.getElementById('upgradeBtn');
      if (up) { up.hidden = !(status && status.backendUpdateAvailable); }
    }

    // ---- attention inbox ----
    function daemonDownModel() {
      return { id: 'daemon:down', tier: 1, tierLabel: '${tierMeta(1).label}', icon: '⊘',
        accent: 'var(--vscode-editorError-foreground)',
        title: "The OpenPhysics engine isn't responding",
        primaryLabel: '', primaryKind: 'none', inlineResolve: false, ackable: false, downstream: null,
        link: { kind: 'none' } };
    }
    function helpNoteModel() {
      return { id: 'help:next_steps', tier: 4, tierLabel: 'FYI', icon: 'ℹ',
        accent: 'var(--vscode-descriptionForeground)',
        title: helpNote.title, titleSegments: helpNote.titleSegments, body: helpNote.body, bodySegments: helpNote.bodySegments,
        primaryLabel: '', primaryKind: 'none', inlineResolve: false, ackable: true, downstream: null,
        link: { kind: 'none' } };
    }
    function renderInbox() {
      // The frontend owns the daemon-absence item: inject it on heartbeat loss
      // (it sorts tier-1, so first); the served list never carries it.
      const served = inbox.items || [];
      const items = (daemonDown ? [daemonDownModel()] : []).concat(served, helpNote ? [helpNoteModel()] : []);
      const empty = document.getElementById('inboxEmpty');
      const badge = document.getElementById('inboxBadge');
      empty.hidden = items.length > 0;
      if (items.length) {
        const topTier = items.reduce(function (lo, it) { return (lo === null || it.tier < lo) ? it.tier : lo; }, null);
        badge.hidden = false;
        badge.textContent = String(items.length);
        badge.className = 'count-badge tier-' + (topTier || 4);
      } else {
        badge.hidden = true;
      }
      // group by tier: each tier caps and expands on its own, so a pile of
      // tier-1 attention items never folds the FYI rows away
      const byTier = {};
      const tierOrder = [];
      for (let i = 0; i < items.length; i++) {
        const it = items[i];
        if (!byTier[it.tier]) { byTier[it.tier] = []; tierOrder.push(it.tier); }
        byTier[it.tier].push(it);
      }
      tierOrder.sort(function (a, b) { return a - b; });
      const keyed = [];
      for (let t = 0; t < tierOrder.length; t++) {
        const tier = tierOrder[t];
        const group = byTier[tier];
        keyed.push({ id: 'div-' + tier, html: '<div class="tier-divider">' + esc(group[0].tierLabel) + '</div>' });
        const open = !!inboxTierExpanded[tier];
        const visible = open ? group : group.slice(0, INBOX_CAP);
        for (let i = 0; i < visible.length; i++) {
          keyed.push({ id: visible[i].id, html: inboxRowHtml(visible[i]), model: visible[i] });
        }
        if (group.length > INBOX_CAP) {
          keyed.push({
            id: 'more-' + tier,
            html: '<div class="more"><button class="linklike" data-tier-more="' + tier + '">' +
              (open ? 'Show less' : (group.length - INBOX_CAP) + ' more →') + '</button></div>'
          });
        }
      }
      OPKeyedList.render(document.getElementById('inbox'), keyed, { itemClass: 'inbox-keyed', onMount: mountInboxRow });
      wireInbox();
      const moreBtns = document.getElementById('inbox').querySelectorAll('[data-tier-more]');
      for (let i = 0; i < moreBtns.length; i++) {
        moreBtns[i].onclick = function () {
          const tier = Number(this.getAttribute('data-tier-more'));
          inboxTierExpanded[tier] = !inboxTierExpanded[tier];
          renderInbox();
        };
      }
      updateResolveButtons();
    }

    function inboxRowHtml(it) {
      const ds = (it.downstream && it.downstream > 0) ? '<span class="ds">+' + it.downstream + ' downstream</span>' : '';
      const own = it.proposalFlag === 'direct' ? '<span>⚑ flagged</span>' : '';
      const inherited = it.flagInheritedFrom ? '<span>Inherited from <button class="linklike" data-act="flag-source">' +
        esc(humanize(it.flagInheritedFrom)) + '</button></span>' :
        it.proposalFlag === 'inherited' ? '<span>⚑ inherited</span>' : '';
      let action = '';
      if (it.primaryKind !== 'none') {
        action = '<button class="linklike" data-act="primary">' + esc(it.primaryLabel) + '</button>';
      }
      // Accept and Reject settle this row's proposed setting. Review opens it.
      const resolve = it.inlineResolve
        ? '<button class="linklike" data-act="accept" title="Apply this proposed change">Accept</button>' +
          ' <button class="linklike" data-act="reject" title="Discard this proposed change">Reject</button> '
        : '';
      const allow = it.loopDispatch
        ? '<button class="linklike" data-act="bless-dispatch">' + esc(ALLOW_DISPATCH_LABEL) + '</button> '
        : '';
      const error = (it.inlineResolve || it.loopDispatch || it.primaryKind === 'recheck')
        ? '<span class="inbox-error" data-inbox-error="' + esc(it.id) + '"></span>'
        : '';
      const dismiss = (it.ackable && it.primaryKind !== 'confirm') ? ' <button class="linklike" data-act="dismiss" title="Dismiss">✕</button>' : '';
      // The summary expands an attached detail body when the item has one;
      // otherwise it deep-links (when the item has a destination), and a bare
      // alert (no body, no link) is inert text. Deep-linking always also lives on
      // the primary action button (spec row model: summary that expands · one
      // action that navigates).
      const hasBody = !!(it.body && String(it.body).length);
      const hasLink = !!(it.link && it.link.kind && it.link.kind !== 'none');
      const open = !!inboxItemExpanded[it.id];
      const caret = hasBody ? '<span class="inbox-caret" data-act="toggle">' + (open ? '▾' : '▸') + '</span>' : '';
      const summaryAct = hasBody ? 'toggle' : (hasLink ? 'open' : 'none');
      const summaryCls = (hasBody || hasLink) ? 'summary linklike' : 'summary';
      const summaryTag = summaryAct === 'none' ? 'span' : 'button';
      // The host sends the body split into its plain runs and the skill
      // invocations between them: a chip per invocation (a token the user types
      // in the agent chat, so a copy is the one thing that helps), and a mount
      // per run. Each mount carries its escaped text, so the row's html still
      // changes when the body does — which is what the keyed reconcile compares.
      const segments = it.bodySegments || [];
      const detail = (hasBody && open)
        ? '<div class="inbox-detail">' + segments.map(function (segment, index) {
            if (segment.token) {
              return '<button class="skill-chip" type="button" data-skill-token="' + esc(segment.text) +
                '" title="Copy ' + esc(segment.text) + '">' + esc(segment.text) + '</button>';
            }
            return '<span data-tex-body="' + index + '">' + esc(segment.text) + '</span>';
          }).join('') + '</div>'
        : '';
      // The title is split the same way as the body: a skill invocation shows
      // as the token it is, and only the plain runs are typeset. A Codex title
      // naming two invocations would otherwise read as one inline math span
      // between its two dollar signs.
      const titleSegments = it.titleSegments || [{ text: it.title, token: false }];
      const titleHtml = it.literalTitle ? esc(it.title) : titleSegments.map(function (segment, index) {
        if (segment.token) {
          return '<span class="skill-token">' + esc(segment.text) + '</span>';
        }
        return '<span data-tex-title="' + index + '">' + esc(segment.text) + '</span>';
      }).join('');
      const token = it.editToken ? ' data-edit-token="' + esc(it.editToken) + '"' : '';
      return '<div class="inbox-row" style="border-left-color:' + esc(it.accent) + '" data-id="' + esc(it.id) + '"' + token + '>' +
        '<span class="icon" title="' + esc(it.tierLabel) + '">' + esc(it.icon) + '</span>' +
        caret +
        '<' + summaryTag + ' class="' + summaryCls + '" data-act="' + summaryAct + '" title="' + esc(it.title) + '">' + titleHtml + '</' + summaryTag + '>' +
        own + inherited + ds + ' ' + resolve + allow + action + error + dismiss +
      '</div>' + detail;
    }

    /** Fill a freshly built or refilled inbox row's mounts from the item's raw
     *  fields. Called by OPKeyedList for exactly those rows, so an untouched row
     *  is neither rebuilt nor re-typeset. */
    function mountInboxRow(el, item) {
      const model = item.model;
      if (!model || !window.OPSmartField) { return; }
      const titleSegments = model.titleSegments || [{ text: model.title, token: false }];
      el.querySelectorAll('[data-tex-title]').forEach(function (node) {
        const segment = titleSegments[Number(node.getAttribute('data-tex-title'))];
        if (segment) { OPSmartField.renderTexInto(node, segment.text); }
      });
      const segments = model.bodySegments || [];
      el.querySelectorAll('[data-tex-body]').forEach(function (node) {
        const segment = segments[Number(node.getAttribute('data-tex-body'))];
        if (segment) { OPSmartField.renderTexInto(node, segment.text); }
      });
    }

    function inboxItemById(id) {
      if (helpNote && id === 'help:next_steps') { return helpNoteModel(); }
      return (inbox.items || []).filter(function (x) { return x.id === id; })[0];
    }

    function wireInbox() {
      document.querySelectorAll('#inbox .inbox-row').forEach(function (row) {
        const id = row.getAttribute('data-id');
        const it = inboxItemById(id);
        if (!it) { return; }
        function bind(action, click) {
          row.querySelectorAll('[data-act="' + action + '"]').forEach(function (el) {
            el.onclick = function () { if (liveInboxElement(row)) { click(); } };
          });
        }
        // Both the caret and the summary toggle the detail (the summary carries
        // data-act="toggle" when the item has a body).
        bind('toggle', function () { inboxItemExpanded[it.id] = !inboxItemExpanded[it.id]; renderInbox(); });
        bind('open', function () { followLink(it); });
        bind('primary', function () { primaryAction(it); });
        bind('flag-source', function () { vscode.postMessage({ type: 'open-node', label: it.flagInheritedFrom }); });
        bind('dismiss', function () {
          if (it.id === 'help:next_steps') { helpNote = null; renderInbox(); return; }
          vscode.postMessage({ type: 'ack-attention', itemId: it.id });
        });
        // The staged edit the row was drawn with, read from the row as the
        // click finds it.
        bind('accept', function () { resolveConfigEdit(it, true, row.getAttribute('data-edit-token')); });
        bind('reject', function () { resolveConfigEdit(it, false, row.getAttribute('data-edit-token')); });
        bind('bless-dispatch', function () {
          setInboxError(it.id, '');
          vscode.postMessage({ type: 'bless-dispatch', itemId: it.id, request: it.loopDispatch });
        });
      });
      // Chips live in the expanded detail, which is a sibling of the row, so
      // they are wired over the whole inbox rather than per row.
      document.querySelectorAll('#inbox [data-skill-token]').forEach(function (chip) {
        chip.onclick = function () {
          if (!liveInboxElement(chip)) { return; }
          vscode.postMessage({ type: 'copy-skill-token', token: chip.getAttribute('data-skill-token') });
        };
      });
    }

    function updateResolveButtons() {
      document.querySelectorAll('#inbox button[data-act="accept"], #inbox button[data-act="reject"]').forEach(function (button) {
        if (liveInboxElement(button)) {
          button.disabled = resolveRequest?.locked === true;
        }
      });
    }

    function resolveConfigEdit(it, accept, editToken) {
      if (resolveRequest?.locked) { return; }
      const requestId = pageId + ':' + (++requestSequence);
      resolveRequest = { editToken, requestId, locked: true };
      updateResolveButtons();
      setInboxError(it.id, '');
      vscode.postMessage({ type: 'resolve-config-edit', itemId: it.id, accept, editToken, requestId });
    }

    function followLink(it) {
      const link = it.link || {};
      if (link.kind === 'node' && link.label) { vscode.postMessage({ type: 'open-node', label: link.label }); }
      // A pending node-edit proposal: the diff, and the two verbs that settle
      // it, live on the proposal panel — this row only points at its card.
      else if (link.kind === 'proposal') { vscode.postMessage({ type: 'open-proposal', proposalId: link.proposalId }); }
      else if (link.kind === 'guidance') { vscode.postMessage({ type: 'open-guidance', entryId: link.entryId }); }
      else if (link.kind === 'target' && link.targetId) {
        // The blocked-target item's body names "Accept blocked" as one of the
        // two exits, so its link lands on that button rather than dropping the
        // user on the card to hunt for it.
        focusTarget(link.targetId, it.type === 'target_blocked' ? '[data-act="accept-blocked"]' : null);
      }
      else if (link.kind === 'settings') { vscode.postMessage({ type: 'open-settings', path: link.path }); }
      // A checkpoint arrival: the sharing panel on the item's origin, with the
      // checkpoints it lists marked. Mirrors sharingLinkFocus() in dashboardModel.ts.
      else if (link.kind === 'sharing' && link.originId) {
        vscode.postMessage({ type: 'open-sharing', originId: link.originId, checkpoints: link.checkpoints || [] });
      }
      else if (link.kind === 'readiness') {
        // kind:"readiness" covers two unrelated item families. The attribution
        // collisions (idless_brief_overlap / codex_hook_not_firing) resolve on
        // the attribution panel; a blocking provider check opens the Settings
        // panel's Readiness group on that check. Mirrors
        // readinessLinkDestination() in dashboardModel.ts, which carries the
        // rationale and the test; this is the inline-script half.
        if (link.checkId && link.checkId !== 'hook_approval' && link.checkId !== 'hook_trust') {
          vscode.postMessage({ type: 'open-readiness', checkId: link.checkId });
        } else {
          vscode.postMessage({ type: 'open-attribution' });
        }
      }
    }

    function recheckItem(it) {
      setInboxError(it.id, '');
      vscode.postMessage({ type: 'recheck-attention', itemId: it.id });
    }

    function primaryAction(it) {
      if (it.primaryKind === 'confirm') { vscode.postMessage({ type: 'ack-attention', itemId: it.id }); }
      // A row whose fix is a host command rather than a navigation; the host
      // runs openphysics.setupBackend, which owns the consent prompt.
      else if (it.primaryKind === 'upgrade') { vscode.postMessage({ type: 'upgrade-backend' }); }
      // The shipped release notes open in the editor's markdown preview, a
      // host command rather than a navigation.
      else if (it.primaryKind === 'release_notes') { vscode.postMessage({ type: 'open-release-notes' }); }
      // Nothing to navigate to: the fix is outside this editor, so the action
      // is to read the verdict again.
      else if (it.primaryKind === 'recheck') { recheckItem(it); }
      else { followLink(it); }
    }

    // ---- activity pulse ----
    function disabledTypeSet() { return new Set(pulse.disabled || []); }

    function renderGrowth() {
      // The graph-growth summary: recent additions off the pulse window,
      // a deep-link into the graph viewer for the full picture. The flag
      // figure is the graph's *current* flagged-node count — an event count
      // would keep rising on unflags and never fall back as flags resolve.
      const all = pulse.rows || [];
      const nodesAdded = all.filter(function (r) { return r.key === 'nodes:create'; }).length;
      const flagged = pulse.flaggedCount || 0;
      const el = document.getElementById('graphGrowth');
      if (!el) { return; }
      const parts = [];
      if (nodesAdded) { parts.push('+' + nodesAdded + ' node' + (nodesAdded === 1 ? '' : 's')); }
      if (flagged) { parts.push(flagged + ' flagged'); }
      el.textContent = '◆ graph' + (parts.length ? ': ' + parts.join(' · ') : '') + ' →';
      el.hidden = false;
      el.onclick = function () { vscode.postMessage({ type: 'open-graph' }); };
    }

    function renderPulse() {
      renderCatbar();
      renderGrowth();
      const disabled = disabledTypeSet();
      const rows = (pulse.rows || []).filter(function (r) {
        return categoryShown(r.category) && !disabled.has(r.key);
      });
      const empty = document.getElementById('pulseEmpty');
      empty.hidden = rows.length > 0;
      if (!rows.length) {
        // Distinguish "nothing happened" from "everything is filtered out".
        empty.textContent = (pulse.rows || []).length
          ? 'Recent activity is hidden by your filters.'
          : 'No activity yet — changes show here as you and your agents work.';
      }
      const keyed = rows.map(function (r) { return { id: 'c' + r.id, html: pulseRowHtml(r), model: r }; });
      OPKeyedList.render(document.getElementById('pulse'), keyed, { onMount: mountPulseRow });
      wirePulse();
      renderPopover();
    }

    function categoryShown(cat) {
      if (solo) { return cat === solo; }
      return hiddenCats[cat] !== true;
    }

    function renderCatbar() {
      const bar = document.getElementById('catbar');
      bar.innerHTML = (pulse.categories || []).map(function (c) {
        const off = (solo && solo !== c.id) || (!solo && hiddenCats[c.id]);
        const soloCls = solo === c.id ? ' solo' : '';
        return '<span class="cattoggle' + (off ? ' off' : '') + soloCls + '" data-cat="' + esc(c.id) + '" title="click: show/hide · right-click: show only this">' + esc(c.icon) + ' ' + esc(c.label) + '</span>';
      }).join('');
      bar.querySelectorAll('[data-cat]').forEach(function (el) {
        const cat = el.getAttribute('data-cat');
        el.onclick = function () { if (solo) { solo = null; } hiddenCats[cat] = !hiddenCats[cat]; renderPulse(); };
        el.oncontextmenu = function (e) { e.preventDefault(); solo = (solo === cat) ? null : cat; renderPulse(); };
      });
    }

    /** Fill a pulse row's text mount from the row's raw text, for exactly the
     *  rows OPKeyedList inserted or refilled. */
    function mountPulseRow(el, item) {
      const row = item.model;
      if (!row || !window.OPSmartField) { return; }
      const text = el.querySelector('[data-tex-text]');
      if (text) { OPSmartField.renderTexInto(text, row.text); }
    }

    function pulseRowHtml(r) {
      const cue = r.cue ? '<span class="cue" title="' + esc(r.cueTitle) + '">' + esc(r.cue) + '</span>' : '';
      const text = (r.link && r.link.kind !== 'none')
        ? '<button class="summary linklike" data-link="1" data-tex-text>' + esc(r.text) + '</button>'
        : '<span class="summary" data-tex-text>' + esc(r.text) + '</span>';
      const isCascade = !!(r.affected && r.affected.length);
      // A judgment run is a filterable type, so it keeps the hide-×; it expands
      // to what it judged as a cascade expands to what it affected.
      const isRun = !!(r.judged && r.judged.length);
      const expandable = isCascade || isRun;
      const open = expandable && pulseExpanded[r.id];
      // Cascade rows are derived consequences, not a filterable event type, so a
      // spacer replaces the hide-× (the category toggle still hides them).
      const hide = isCascade
        ? '<span class="hide-type" aria-hidden="true"></span>'
        : '<button class="hide-type" data-hide title="Hide this event type (same as unticking it in filter)">×</button>';
      // The drill-down caret trails the sentence it expands — beside the text,
      // clear of the attribution column (actor chip + confidence cue), and not
      // across the row's stretch gap.
      const toggle = expandable
        ? '<button class="cascade-toggle" data-cascade-toggle title="' + esc(isRun ? JUDGED_TITLE : 'Show affected nodes') + '">' + (open ? '▾' : '▸') + '</button>'
        : '';
      const affected = open && isCascade
        ? '<div class="cascade-affected">' + r.affected.map(function (lbl) {
            return '<button class="cascade-node linklike" data-cascade-node="' + esc(lbl) + '">' + esc(humanize(lbl)) + '</button>';
          }).join('') + '</div>'
        : '';
      const judged = open && isRun
        ? '<div class="judged-items">' + r.judged.map(judgedItemHtml).join('') + '</div>'
        : '';
      return '<div class="pulse-row' + (expandable ? ' cascade' : '') + '" data-id="' + esc(r.id) + '" data-typekey="' + esc(r.key) + '">' +
        hide +
        '<span class="time">' + esc(r.time) + '</span>' +
        '<span class="actor ' + esc(r.actor) + '">' + esc(ACTOR_LABELS[r.actor] || r.actor) + '</span>' + cue +
        text + toggle + (expandable ? '<span class="spacer"></span>' : '') +
      '</div>' + affected + judged;
    }

    /** One line of an expanded run; the label, as stored, a link where the
     *  item opens something (a node or a draft by its label, a target by id). */
    function judgedItemHtml(it) {
      const label = '«' + esc(it.label) + '»';
      const link = it.link || { kind: 'none' };
      const shown = link.kind === 'node'
        ? '<button class="judged-link linklike" data-judged-node="' + esc(link.label) + '">' + label + '</button>'
        : link.kind === 'target'
          ? '<button class="judged-link linklike" data-judged-target="' + esc(link.targetId) + '">' + label + '</button>'
          : label;
      return '<div class="judged-item">' + esc(it.before) + shown + esc(it.after) + '</div>';
    }

    function pulseRowById(id) { return (pulse.rows || []).filter(function (x) { return String(x.id) === String(id); })[0]; }

    function wirePulse() {
      document.querySelectorAll('#pulse .pulse-row').forEach(function (row) {
        const hideEl = row.querySelector('[data-hide]');
        if (hideEl) { hideEl.onclick = function () { vscode.postMessage({ type: 'toggle-pulse-type', key: row.getAttribute('data-typekey'), enabled: false }); }; }
        const toggleEl = row.querySelector('[data-cascade-toggle]');
        if (toggleEl) { toggleEl.onclick = function () { const id = row.getAttribute('data-id'); pulseExpanded[id] = !pulseExpanded[id]; renderPulse(); }; }
        const link = row.querySelector('[data-link]');
        if (!link) { return; }
        const r = pulseRowById(row.getAttribute('data-id'));
        link.onclick = function () {
          if (!r || !r.link) { return; }
          if (r.link.kind === 'node' && r.link.label) { vscode.postMessage({ type: 'open-node', label: r.link.label }); }
          else if (r.link.kind === 'target' && r.link.targetId) { focusTarget(r.link.targetId); }
        };
      });
      document.querySelectorAll('#pulse [data-cascade-node]').forEach(function (b) {
        b.onclick = function () { vscode.postMessage({ type: 'open-node', label: b.getAttribute('data-cascade-node') }); };
      });
      document.querySelectorAll('#pulse [data-judged-node]').forEach(function (b) {
        b.onclick = function () { vscode.postMessage({ type: 'open-node', label: b.getAttribute('data-judged-node') }); };
      });
      document.querySelectorAll('#pulse [data-judged-target]').forEach(function (b) {
        b.onclick = function () { focusTarget(b.getAttribute('data-judged-target')); };
      });
    }

    function renderPopover() {
      const pop = document.getElementById('pulsePopover');
      pop.hidden = !popoverOpen;
      if (!popoverOpen) { return; }
      const disabled = disabledTypeSet();
      // The full taxonomy, always — every category and its operation buckets,
      // independent of what is currently on screen.
      pop.innerHTML = '<div class="muted" style="font-size:0.8em;margin-bottom:6px">Saved filter — unchecked types stay hidden from the feed.</div>' +
        (pulse.taxonomy || []).map(function (g) {
          return '<div class="cat"><b>' + esc(g.label) + '</b><div class="op-row">' + g.ops.map(function (o) {
            const key = g.category + ':' + o.op;
            return '<label><input type="checkbox" data-key="' + esc(key) + '"' + (disabled.has(key) ? '' : ' checked') + ' /> ' + esc(o.label) + '</label>';
          }).join('') + '</div></div>';
        }).join('');
      pop.querySelectorAll('[data-key]').forEach(function (cb) {
        cb.onchange = function () { vscode.postMessage({ type: 'toggle-pulse-type', key: cb.getAttribute('data-key'), enabled: cb.checked }); };
      });
    }

    // ---- targets board ----
    function focusTarget(id, emphasizeSelector) {
      // reveal the card wherever it hides: the collapsed Done section, the
      // active-only filter, or its own collapsed state — then jump + flash
      const row = (board.cards || []).find(function (c) { return c.id === id; });
      let dirty = false;
      if (row && row.confirmed && !doneOpen) { doneOpen = true; dirty = true; }
      if (row && activeOnly && !row.active) {
        activeOnly = false; dirty = true;
        const ao = document.getElementById('activeOnly'); if (ao) { ao.checked = false; }
      }
      if (!expanded[id]) { expanded[id] = true; dirty = true; }
      if (dirty) { renderBoard(); }
      const c2 = document.querySelector('.target-card[data-id="' + cssEsc(id) + '"]');
      if (c2) { c2.scrollIntoView({ block: 'center' }); c2.classList.add('op-flash'); c2.addEventListener('animationend', function () { c2.classList.remove('op-flash'); }, { once: true }); }
      // An inbox item whose body names a specific control (the blocked target's
      // "Accept blocked") lands the user on that control, not merely on the
      // card — focus so it is also reachable by keyboard from the inbox.
      const emphasized = c2 && emphasizeSelector ? c2.querySelector(emphasizeSelector) : null;
      if (emphasized) { emphasized.focus({ preventScroll: true }); }
    }
    function cssEsc(v) { return String(v).replace(/["\\\\]/g, '\\\\$&'); }

    // The rebuild guard for plain text inputs (the artifact-reference box):
    // smart-fields have their own isEditing() cover, but a native input holds
    // uncommitted text the innerHTML rebuild would silently drop.
    function boardHoldsText() {
      const el = document.activeElement;
      if (!el || !el.matches || !el.matches('input[type="text"], textarea')) { return false; }
      const host = document.getElementById('board');
      const done = document.getElementById('doneSection');
      return Boolean((host && host.contains(el)) || (done && done.contains(el)));
    }
    let boardDirty = false;
    /** Raw staged values in the order their mounts appear across the board; the
     *  cards render the escaped text and mountPendingEditValues fills them. */
    let boardPendingEditMounts = [];

    function renderBoard() {
      // Don't rebuild the board out from under an in-progress edit (an SSE
      // targets_changed would otherwise drop focus + unsaved text): smart-field
      // edits via isEditing(), native text inputs via boardHoldsText(). The data
      // is already stashed in the board state, so the deferred repaint (focusout
      // below, or the next SSE) paints the fresh state.
      if (OPSmartField.isEditing() || boardHoldsText()) { boardDirty = true; return; }
      boardDirty = false;
      boardPendingEditMounts = [];
      renderDispatch();
      const cards = (board.cards || []).filter(function (c) { return !activeOnly || c.active; });
      const main = cards.filter(function (c) { return !c.confirmed; });
      const done = cards.filter(function (c) { return c.confirmed; })
        .sort(function (a, b) { return (b.lastModifiedAt || '').localeCompare(a.lastModifiedAt || ''); });
      const head = document.getElementById('boardHead');
      head.innerHTML = main.length
        ? '<span class="col-grip"></span>' +
          '<span class="col-active" title="' + esc(ACTIVE_HOVER) + '">Active</span>' +
          '<span class="col-target">Target</span>'
        : '';
      const root = document.getElementById('board');
      if (!main.length && !done.length) {
        root.innerHTML = '<div class="empty">No targets yet. Click “+ Add target”, or let the <em>Assistant</em> propose targets.</div>';
      } else {
        root.innerHTML = main.map(cardHtml).join('');
      }
      wireBoard(root);
      renderDone(done);
      // Re-mount smart-fields for the (now visible) expanded cards, dropping any
      // prior mounts first; only expanded cards carry mount placeholders.
      OPSmartField.reset();
      mountBoardFields();
      mountPendingEditValues();
    }

    /** Fill each staged value's mount from the raw value the card model carries.
     *  Runs after both card lists are in the DOM, so one pass covers them. */
    function mountPendingEditValues() {
      document.querySelectorAll('[data-tex-pending]').forEach(function (el) {
        const text = boardPendingEditMounts[Number(el.getAttribute('data-tex-pending'))];
        if (text != null) { OPSmartField.renderTexInto(el, text); }
      });
    }

    function renderDispatch() {
      const el = document.getElementById('dispatch');
      // With no targets at all there is nothing to toggle — the board's own
      // empty state does the teaching.
      if (!(board.cards || []).length) { el.textContent = ''; return; }
      const n = board.activeCount || 0;
      if (n > 0) {
        const cmd = (status.skillPrefix || '') + 'openphysics-orchestrator';
        el.innerHTML = n + ' active · dispatch with ' +
          '<button class="linklike" id="copyDispatch" title="Copy to clipboard">⧉ <code>' + esc(cmd) + '</code></button>' +
          ' in your provider’s chat';
        const btn = document.getElementById('copyDispatch');
        if (btn) { btn.onclick = function () { vscode.postMessage({ type: 'copy-dispatch', text: cmd }); }; }
      } else { el.textContent = 'No active targets — toggle a target active to dispatch it.'; }
    }

    function renderDone(done) {
      const el = document.getElementById('doneSection');
      if (!done.length) { el.innerHTML = ''; return; }
      el.innerHTML = '<div class="done-head" id="doneHead">' + (doneOpen ? '▾' : '▸') + ' Done (' + done.length + ')</div>' +
        (doneOpen ? '<div id="doneList">' + done.map(cardHtml).join('') + '</div>' : '');
      document.getElementById('doneHead').onclick = function () { doneOpen = !doneOpen; renderBoard(); };
      if (doneOpen) { wireBoard(document.getElementById('doneList')); }
    }

    function warnBadge(c) {
      const parts = [];
      if (c.unmetCount > 0) { parts.push(c.unmetCount + (c.unmetCount === 1 ? ' dependency' : ' dependencies') + ' not yet complete'); }
      if (c.flaggedSuggested && c.flaggedSuggested.length) {
        parts.push('flagged suggested node' + (c.flaggedSuggested.length === 1 ? '' : 's') + ': ' + c.flaggedSuggested.map(humanize).join(', '));
      }
      return parts.length ? '<span class="dep unmet" title="' + esc(parts.join(' · ')) + '">⚠</span>' : '';
    }
    function cardHtml(c) {
      const open = expanded[c.id];
      const collapsed = '<div class="collapsed-row">' +
        '<span class="grip" data-grip title="Drag to reorder">⋮⋮</span>' +
        '<label class="active-cell" title="' + esc(ACTIVE_HOVER) + '"><input type="checkbox" data-act="active"' + (c.active ? ' checked' : '') + ' /></label>' +
        '<span class="label" title="' + esc(c.label) + '">' + esc(c.label) + '</span>' +
        '<span class="pill type-' + esc(c.type) + '" title="' + esc(TYPE_HOVERS[c.type] || '') + '">' + esc(c.type) + '</span>' +
        statePill(c) +
        warnBadge(c) +
        confirmAffordance(c) +
        collapsedReadyAffordance(c) +
        '<button class="expand-toggle" data-act="toggle">' + (open ? '▾' : '▸') + '</button>' +
      '</div>';
      const detail = '<div class="detail">' + (open ? detailInner(c) : '') + '</div>';
      return '<div class="target-card' + (c.active ? ' active' : '') + (open ? ' open' : '') + '" data-id="' + esc(c.id) + '" data-state="' + esc(c.state) + '"' +
        (c.incompleteReport ? ' data-marker="incomplete-report"' : '') + ' draggable="false">' +
        '<div class="accent"></div><div class="body">' + collapsed + detail + '</div></div>';
    }

    // The state pill. An in-flight target with no dispatch in motion, whose
    // loop's closing report came back incomplete, reads the incomplete-report label
    // and hover in place of its state's; its controls stay the state's.
    function statePill(c) {
      if (c.incompleteReport) {
        return '<span class="pill incomplete-report" title="' + esc(INCOMPLETE_REPORT_HOVER) + '">' + esc(INCOMPLETE_REPORT_LABEL) + '</span>';
      }
      return '<span class="pill state-' + esc(c.state) + '" title="' + esc(STATE_HOVERS[c.state] || '') + '">' + esc(c.state) + '</span>';
    }

    function fieldSpec(field) {
      return TARGET_FIELDS.filter(function (f) { return f.field === field; })[0];
    }

    function fieldLabel(spec) {
      const info = spec.help
        ? ' <span class="op-info" title="' + esc(spec.help) + '" aria-label="' + esc(spec.help) + '">i</span>'
        : '';
      return '<label>' + esc(spec.label) + info + '</label>';
    }

    function fieldMount(c, spec) {
      return fieldLabel(spec) + '<div data-sf-mount data-sf-id="target:' + esc(c.id) + ':' + spec.field + '"></div>';
    }

    function detailInner(c) {
      const primary = TARGET_FIELDS.filter(function (f) { return f.primary; });
      const labelMount = fieldMount(c, primary[0]);
      const restPrimary = primary.slice(1).map(function (f) { return f.field === 'suggested_stages' ? stagesWidget(c) : fieldMount(c, f); }).join('');
      const typeSel = '<label>Type</label><select data-edit-type>' +
        TARGET_TYPES.map(function (t) { return '<option value="' + t + '"' + (c.type === t ? ' selected' : '') + '>' + t + '</option>'; }).join('') + '</select>';
      const more = moreOpen[c.id];
      const moreDetail = more ? ('<div class="more-detail">' + secondaryFields(c) + '</div>') : '';
      return labelMount + typeSel + restPrimary +
        '<div class="more-toggle" data-more>' + (more ? '▾ Fewer fields' : '▸ More fields (dependencies, suggested nodes…)') + '</div>' +
        moreDetail +
        revisionWarningBlock(c) +
        pendingEditBlock(c) +
        '<div class="actions">' + lifecycleButtons(c) +
          '<button class="secondary" data-act="delete">Delete…</button>' +
          '<span class="target-error" data-target-error="' + esc(c.id) + '">' + esc(targetErrorFor(c)) + '</span>' +
        '</div>';
    }

    // The last write on this card bumped the target revision: prior-revision
    // briefs/reports/(pre)nodes are superseded but preserved, and the user has
    // to resolve that open work deliberately. Rendered as a standing notice
    // rather than a toast, so it does not evaporate before it is read.
    function revisionWarningBlock(c) {
      const msg = revisionWarnings[c.id];
      if (!msg) { return ''; }
      return '<div class="revision-warning">' +
        '<div class="revision-warning-head">⚠ Revision bumped</div>' +
        '<div>' + esc(msg) + '</div>' +
        '<div class="actions"><button class="secondary" data-act="dismiss-revision-warning">Dismiss</button></div>' +
        '</div>';
    }

    // A staged agent edit gates on the user: show the proposed values and what
    // accepting does — which depends on whether the target's revision can still
    // be bumped, so the copy names both outcomes rather than promising one.
    function pendingEditBlock(c) {
      if (!c.pendingEdit) { return ''; }
      const rows = Object.keys(c.pendingEdit.fields).sort().map(function (f) {
        const v = c.pendingEdit.fields[f];
        const text = Array.isArray(v) ? v.join(' · ') : String(v);
        const label = f.replace(/_/g, ' ');
        const slot = boardPendingEditMounts.push(text) - 1;
        return '<div class="pending-edit-row"><b>' + esc(label) + '</b>: ' +
          '<span data-tex-pending="' + slot + '">' + esc(text) + '</span></div>';
      }).join('');
      const token = c.pendingEdit.editToken ? ' data-edit-token="' + esc(c.pendingEdit.editToken) + '"' : '';
      return '<div class="pending-edit"' + token + '>' +
        '<div class="pending-edit-head">An agent proposes these changes. Accepting restarts the review loop when the target\\'s revision can still be bumped; a target with curated nodes refuses — Reject clears the proposal.</div>' +
        rows +
        '<div class="actions">' +
          '<button data-pending="accept">Accept</button>' +
          '<button class="secondary" data-pending="reject">Reject</button>' +
        '</div></div>';
    }

    function secondaryFields(c) {
      return nodePicker(c) + depPicker(c) + artifactPicker(c) +
        '<label class="muted" style="margin-top:8px"><input type="checkbox" data-edit-makeplan' + (c.makePlan ? ' checked' : '') + ' /> Make a plan if the target has none</label>';
    }

    // Suggested nodes: pick from existing graph-node labels; chosen nodes render
    // as removable, deep-linking chips.
    function nodePicker(c) {
      const chosen = c.suggestedNodes || [];
      const opts = (board.nodeOptions || []).filter(function (n) { return chosen.indexOf(n) < 0; });
      const select = opts.length
        ? '<select class="op-add" data-add-field="suggested_nodes"><option value="">+ add node…</option>' + opts.map(function (n) { return '<option value="' + esc(n) + '">' + esc(n) + '</option>'; }).join('') + '</select>'
        : '<span class="muted">' + (chosen.length ? 'Every graph node is already suggested.' : 'No graph nodes yet — suggestions unlock as the graph grows.') + '</span>';
      const chips = chosen.length
        ? '<div class="op-chips">' + chosen.map(function (n) {
            const flags = c.suggestedNodeFlags && c.suggestedNodeFlags[n];
            const own = flags && flags.flagSource === 'direct' ? ' ⚑ flagged' : '';
            const inherited = flags && flags.flagInheritedFrom
              ? ' ⚑ inherited from <button class="linklike" data-node="' + esc(flags.flagInheritedFrom) + '">' +
                esc(humanize(flags.flagInheritedFrom)) + '</button>' :
                flags && flags.flagSource === 'inherited' ? ' ⚑ inherited' : '';
            return '<span class="op-chip"><button class="linklike" data-node="' + esc(n) + '" title="Open node">' + esc(humanize(n)) + '</button>' +
              own + inherited +
              '<button class="op-x" data-remove-field="suggested_nodes" data-remove-value="' + esc(n) + '" title="Remove">×</button></span>';
          }).join('') + '</div>'
        : '';
      return '<label>Suggested nodes</label><div class="op-picker">' + select + chips + '</div>';
    }

    // Suggested artifacts: workspace-relative file paths (host file-picker) plus
    // free-text external refs (DOIs, arXiv ids, titles); shown as removable chips.
    function artifactPicker(c) {
      const chosen = c.suggestedArtifacts || [];
      const chips = chosen.length
        ? '<div class="op-chips">' + chosen.map(function (a) {
            return '<span class="op-chip">' + esc(a) +
              '<button class="op-x" data-remove-field="suggested_artifacts" data-remove-value="' + esc(a) + '" title="Remove">×</button></span>';
          }).join('') + '</div>'
        : '';
      return '<label>Suggested artifacts</label><div class="op-picker">' +
        '<button class="op-add" data-pick-artifacts>＋ add file…</button>' +
        '<span class="op-artifact-add"><input type="text" class="op-artifact-text" data-artifact-text placeholder="add a DOI / arXiv id / title…" />' +
        '<button class="op-add" data-add-artifact-text>Add ref</button></span>' +
        chips + '</div>';
    }

    // Dependencies: pick from the other targets (label shown and stored — the
    // backend resolves dependencies by label). Chosen deps render as removable
    // chips carrying advisory known/complete status.
    function depPicker(c) {
      const chosenLabels = c.dependencyLabels || [];
      const targets = (board.targetOptions || []).filter(function (t) { return t.id !== c.id; });
      const opts = targets.filter(function (t) { return chosenLabels.indexOf(t.label) < 0; });
      const select = opts.length
        ? '<select class="op-add" data-add-field="dependencies"><option value="">+ add dependency…</option>' + opts.map(function (t) { return '<option value="' + esc(t.label) + '">' + esc(t.label) + '</option>'; }).join('') + '</select>'
        : '<span class="muted">' + (targets.length ? 'Every other target is already a dependency.' : 'No other targets to depend on yet.') + '</span>';
      const statusByLabel = {};
      (c.dependencies || []).forEach(function (d) { statusByLabel[d.label] = d; });
      const chips = chosenLabels.length
        ? '<div class="op-chips">' + chosenLabels.map(function (label) {
            const d = statusByLabel[label] || { label: label, known: false, complete: false, state: null };
            const cls = !d.known ? 'op-chip unknown' : (d.complete ? 'op-chip' : 'op-chip unmet');
            const icon = !d.known ? '?' : (d.complete ? '✓' : '⚠');
            const tip = d.known ? ('«' + esc(d.label) + '» — ' + (d.complete ? 'complete' : 'not yet complete') + (d.state ? ' (' + esc(d.state) + ')' : '')) : ('«' + esc(label) + '» — unknown target');
            return '<span class="' + cls + '" title="' + tip + '">' + icon + ' ' + esc(d.label) +
              '<button class="op-x" data-remove-field="dependencies" data-remove-value="' + esc(label) + '" title="Remove">×</button></span>';
          }).join('') + '</div>'
        : '';
      return '<label>Dependencies</label><div class="op-picker">' + select + chips + '</div>';
    }

    // Suggested Stages are an ordered list of TeX smart-fields. The trailing blank
    // row is the add affordance; clearing an existing row drops it on save.
    function stagesWidget(c) {
      const rows = c.stageRows || [];
      const body = rows.map(function (_r, i) { return stageRow(c.id, i); }).join('') + stageRow(c.id, rows.length);
      return fieldLabel(fieldSpec('suggested_stages')) + '<ol class="op-stage-list">' + body + '</ol>';
    }

    function stageRow(id, index) {
      return '<li class="op-stage">' +
        '<div data-stage-mount data-stage-id="' + esc(id) + '" data-stage-index="' + index + '"></div>' +
        '</li>';
    }

    function mountBoardFields() {
      document.querySelectorAll('#board [data-sf-mount], #doneSection [data-sf-mount]').forEach(function (el) {
        const fieldId = el.getAttribute('data-sf-id');
        const parts = fieldId.split(':');
        const field = parts[parts.length - 1];
        const id = parts.slice(1, -1).join(':');
        const spec = TARGET_FIELDS.filter(function (f) { return f.field === field; })[0];
        const c = cardById(id);
        if (!spec || !c) { return; }
        const handle = OPSmartField.mount(el, {
          fieldId: fieldId, value: fieldValue(c, field), kind: spec.kind,
          multiline: spec.multiline, label: spec.label, placeholder: spec.placeholder,
          revision: null, debounceMs: 1200
        });
        if (focusAfterMount === fieldId) { focusAfterMount = null; handle.focus(); }
      });
      // Per-Stage TeX smart-fields (fieldId stage:<targetId>:<index>); the blank
      // trailing row mounts an empty field that becomes a new Stage when edited.
      document.querySelectorAll('#board [data-stage-mount], #doneSection [data-stage-mount]').forEach(function (el) {
        const id = el.getAttribute('data-stage-id');
        const index = Number(el.getAttribute('data-stage-index'));
        const c = cardById(id);
        const rows = (c && c.stageRows) || [];
        const text = index < rows.length ? rows[index] : '';
        OPSmartField.mount(el, {
          fieldId: 'stage:' + id + ':' + index, value: text, kind: 'tex',
          multiline: false, label: 'Stage', placeholder: '+ add stage', revision: null, debounceMs: 1200
        });
      });
    }

    function fieldValue(c, field) {
      if (field === 'label') { return c.label || ''; }
      if (field === 'deliverables') { return (c.deliverables || []).join('\\n'); }
      if (field === 'suggested_stages') { return (c.suggestedStages || []).join('\\n'); }
      if (field === 'suggested_nodes') { return (c.suggestedNodes || []).join('\\n'); }
      if (field === 'dependencies') { return (c.dependencyLabels || []).join('\\n'); }
      if (field === 'one_off_instructions') { return (c.oneOffInstructions || []).join('\\n'); }
      return '';
    }

    function confirmAffordance(c) {
      if (c.state === 'completed' && !c.confirmed) { return '<button class="linklike" data-act="confirm" title="Confirm done — sign off and file under Done">✓?</button>'; }
      return '';
    }

    // Ready a collapsed draft without expanding it. Reuses the data-transition
    // contract (wired in wireBoard, gated + focused by the host's Accept path),
    // so an incomplete draft is refused inline; the sibling error span shows the
    // refusal without needing the card open.
    function collapsedReadyAffordance(c) {
      if (c.state !== 'draft') { return ''; }
      return '<button class="secondary" data-transition="ready" title="Ready this draft for dispatch">Mark ready</button>' +
        '<span class="target-error" data-target-error="' + esc(c.id) + '">' + esc(targetErrorFor(c)) + '</span>';
    }

    function lifecycleButtons(c) {
      const t = [];
      // Mark ready = ready the draft for dispatch and focus it (active) in one press.
      if (c.state === 'draft') { t.push(btn('accept', 'Mark ready', 'ready')); }
      if (c.state === 'ready') { t.push(btn('demote', 'Demote to draft', 'draft')); }
      if (c.state === 'blocked') {
        // The blocker's reason lives in the blocking report, not on the card —
        // deep-link into the comms browser filtered to this target's reports.
        t.push('<button class="secondary" data-act="why" title="Open the reports behind this blocker">Why?</button>');
        // The blocker's other class: the plan is fine and the loop is waiting on
        // an answer. Continuing on the same revision keeps every brief, report,
        // and judgment linked, which the plan-changing edit does not.
        // Human-exclusive, so the host gates it behind a confirm dialog.
        t.push('<button class="secondary" data-act="resume" title="Continue this target where it stopped — same plan, same revision; the loop keeps its briefs, reports, and judgments">Resume…</button>');
        // The blocked-target attention item's other exit: complete the target
        // as it stands, at its current revision. The user's button, behind a
        // confirm dialog; an agent's target.accept_blocked commits it only
        // under the effective workflow.auto_target.
        t.push('<button class="secondary" data-act="accept-blocked" title="Complete this target as it stands — the blocker is non-essential; no revision bump">Accept blocked…</button>');
      }
      // A completed target continues on the same plan through Resume: the
      // revision holds, so approvals, briefs, and reports stay linked. A plan
      // change is a content edit instead, which bumps and re-readies.
      // Human-exclusive, so the host gates it behind a confirm dialog.
      if (c.state === 'completed') { t.push('<button class="secondary" data-act="resume" title="Continue this target on the same revision — e.g. a review pass or another round; approvals, briefs, and reports stay linked">Resume…</button>'); }
      // Hand-complete: available from every non-completed state; the button is
      // the user's sign-off, so the host gates it behind a confirm dialog. An
      // agent's target.complete has this reach only under the effective
      // workflow.auto_target, and leaves the confirm-done item to the user.
      if (c.state !== 'completed') {
        t.push('<button class="secondary" data-act="complete" title="Mark this target completed — no more work will be done on it">Mark completed…</button>');
      }
      return t.join('');
    }
    function btn(act, label, to, title) { return '<button class="secondary" data-transition="' + to + '"' + (title ? ' title="' + esc(title) + '"' : '') + '>' + esc(label) + '</button>'; }

    function cardById(id) { return (board.cards || []).filter(function (x) { return x.id === id; })[0]; }

    function wireBoard(root) {
      if (!root) { return; }
      root.querySelectorAll('.target-card').forEach(function (card) {
        const id = card.getAttribute('data-id');
        const toggleCard = function () { expanded[id] = !expanded[id]; renderBoard(); };
        card.querySelector('[data-act="toggle"]').onclick = toggleCard;
        const cardHead = card.querySelector('.collapsed-row');
        if (cardHead) {
          cardHead.style.cursor = 'pointer';
          cardHead.onclick = function (e) {
            // Whole-header click expands/collapses, except on the row's own
            // interactive controls (checkbox, confirm/toggle buttons, grip).
            if (e.target.closest('input, button, select, textarea, a, label, [data-grip]')) { return; }
            toggleCard();
          };
        }
        const activeCb = card.querySelector('[data-act="active"]');
        if (activeCb) { activeCb.onchange = function () { vscode.postMessage({ type: 'target-active', targetId: id, active: activeCb.checked }); }; }
        const confirmEl = card.querySelector('[data-act="confirm"]');
        if (confirmEl) { confirmEl.onclick = function () { vscode.postMessage({ type: 'ack-attention', itemId: 'target_completed:' + id }); }; }
        const delEl = card.querySelector('[data-act="delete"]');
        if (delEl) { delEl.onclick = function () { const c = cardById(id); vscode.postMessage({ type: 'target-delete', targetId: id, label: c ? c.label : id }); }; }
        const whyEl = card.querySelector('[data-act="why"]');
        if (whyEl) { whyEl.onclick = function () { vscode.postMessage({ type: 'open-comms', targetId: id, kind: 'report' }); }; }
        const resumeEl = card.querySelector('[data-act="resume"]');
        if (resumeEl) {
          resumeEl.onclick = function () {
            setLocalTargetError(id, '');
            const c = cardById(id);
            vscode.postMessage({ type: 'target-resume', targetId: id, label: c ? c.label : id });
          };
        }
        const acceptBlockedEl = card.querySelector('[data-act="accept-blocked"]');
        if (acceptBlockedEl) {
          acceptBlockedEl.onclick = function () {
            setLocalTargetError(id, '');
            const c = cardById(id);
            vscode.postMessage({ type: 'target-accept-blocked', targetId: id, label: c ? c.label : id });
          };
        }
        const completeEl = card.querySelector('[data-act="complete"]');
        if (completeEl) {
          completeEl.onclick = function () {
            setLocalTargetError(id, '');
            const c = cardById(id);
            vscode.postMessage({ type: 'target-complete', targetId: id, label: c ? c.label : id });
          };
        }
        const dismissWarnEl = card.querySelector('[data-act="dismiss-revision-warning"]');
        if (dismissWarnEl) { dismissWarnEl.onclick = function () { delete revisionWarnings[id]; renderBoard(); }; }
        const moreEl = card.querySelector('[data-more]');
        if (moreEl) { moreEl.onclick = function () { moreOpen[id] = !moreOpen[id]; renderBoard(); }; }
        const typeSel = card.querySelector('[data-edit-type]');
        if (typeSel) { typeSel.onchange = function () { vscode.postMessage({ type: 'target-update', targetId: id, payload: { type: typeSel.value } }); }; }
        const makePlan = card.querySelector('[data-edit-makeplan]');
        if (makePlan) { makePlan.onchange = function () { vscode.postMessage({ type: 'target-update', targetId: id, payload: { make_plan_if_none_present: makePlan.checked } }); }; }
        card.querySelectorAll('[data-transition]').forEach(function (b) {
          // The pre-clear repaints the card mid-handler. Everything this
          // handler needs from the DOM is gathered before that, so the message
          // it posts never depends on what the repaint did to these nodes.
          b.onclick = function () {
            const toState = b.getAttribute('data-transition');
            setLocalTargetError(id, '');
            vscode.postMessage({ type: 'target-transition', targetId: id, toState: toState });
          };
        });
        card.querySelectorAll('[data-pending]').forEach(function (b) {
          b.onclick = function () {
            const accept = b.getAttribute('data-pending') === 'accept';
            // The staged edit this block was drawn with, taken before the
            // pre-clear draws the board again: the page may still show an
            // earlier staging than the card's model holds.
            const block = b.closest('.pending-edit');
            const editToken = block ? block.getAttribute('data-edit-token') : null;
            setLocalTargetError(id, '');
            vscode.postMessage({ type: 'target-pending-edit', targetId: id, accept: accept, editToken: editToken || null });
          };
        });
        card.querySelectorAll('[data-node]').forEach(function (b) {
          b.onclick = function () { vscode.postMessage({ type: 'open-node', label: b.getAttribute('data-node') }); };
        });
        card.querySelectorAll('[data-add-field]').forEach(function (sel) {
          sel.onchange = function () {
            const value = sel.value;
            if (!value) { return; }
            const field = sel.getAttribute('data-add-field');
            const values = chosenFor(cardById(id), field);
            if (values.indexOf(value) < 0) { values.push(value); }
            vscode.postMessage({ type: 'target-list-save', targetId: id, field: field, values: values });
          };
        });
        card.querySelectorAll('[data-remove-field]').forEach(function (b) {
          b.onclick = function () {
            const field = b.getAttribute('data-remove-field');
            const value = b.getAttribute('data-remove-value');
            const values = chosenFor(cardById(id), field).filter(function (v) { return v !== value; });
            vscode.postMessage({ type: 'target-list-save', targetId: id, field: field, values: values });
          };
        });
        card.querySelectorAll('[data-pick-artifacts]').forEach(function (b) {
          b.onclick = function () {
            vscode.postMessage({ type: 'target-artifact-pick', targetId: id, current: chosenFor(cardById(id), 'suggested_artifacts') });
          };
        });
        card.querySelectorAll('[data-artifact-text]').forEach(function (input) {
          function commit() {
            const value = (input.value || '').trim();
            if (!value) { return; }
            const values = chosenFor(cardById(id), 'suggested_artifacts');
            if (values.indexOf(value) < 0) { values.push(value); }
            input.value = '';
            vscode.postMessage({ type: 'target-list-save', targetId: id, field: 'suggested_artifacts', values: values });
          }
          input.onkeydown = function (e) { if (e.key === 'Enter') { e.preventDefault(); commit(); } };
          const addBtn = input.parentElement ? input.parentElement.querySelector('[data-add-artifact-text]') : null;
          if (addBtn) { addBtn.onclick = commit; }
        });
        wireDrag(card, id);
      });
    }

    function chosenFor(c, field) {
      if (!c) { return []; }
      return (field === 'dependencies' ? (c.dependencyLabels || []) : field === 'suggested_artifacts' ? (c.suggestedArtifacts || []) : (c.suggestedNodes || [])).slice();
    }

    function wireDrag(card, id) {
      const grip = card.querySelector('[data-grip]');
      if (grip) { grip.onmousedown = function () { card.setAttribute('draggable', 'true'); }; }
      card.ondragstart = function (e) { dragId = id; e.dataTransfer.effectAllowed = 'move'; };
      card.ondragend = function () { dragId = null; card.setAttribute('draggable', 'false'); clearDrop(); };
      card.ondragover = function (e) {
        if (!dragId || dragId === id) { return; }
        e.preventDefault();
        clearDrop();
        const rect = card.getBoundingClientRect();
        card.classList.add(e.clientY < rect.top + rect.height / 2 ? 'drop-before' : 'drop-after');
      };
      card.ondrop = function (e) {
        if (!dragId || dragId === id) { return; }
        e.preventDefault();
        const rect = card.getBoundingClientRect();
        const place = e.clientY < rect.top + rect.height / 2 ? 'before' : 'after';
        reorder(dragId, id, place);
        clearDrop();
      };
    }
    function clearDrop() { document.querySelectorAll('.drop-before,.drop-after').forEach(function (el) { el.classList.remove('drop-before'); el.classList.remove('drop-after'); }); }

    function reorder(drag, target, place) {
      const order = (board.cards || []).map(function (c) { return c.id; });
      const without = order.filter(function (x) { return x !== drag; });
      const idx = without.indexOf(target);
      if (idx < 0) { return; }
      const at = place === 'after' ? idx + 1 : idx;
      const next = without.slice(0, at).concat([drag]).concat(without.slice(at));
      vscode.postMessage({ type: 'reorder', order: next });
    }

    // ---- wiring ----
    document.getElementById('activeOnly').onchange = function (e) { activeOnly = e.target.checked; renderBoard(); };
    // Add an empty draft target, opened expanded for immediate editing (the host
    // assigns a placeholder label the user renames in the label smart-field).
    document.getElementById('addTarget').onclick = function () { vscode.postMessage({ type: 'target-create' }); };

    // Graph → target hand-off: ⌃C on the graph copies the selected node
    // labels; ⌃V over a target card lands them in its suggested nodes. Pastes
    // into text fields keep their native meaning. The receiving card is the
    // one under the paste target (e.g. a focused picker), else the card under
    // the mouse, else the single expanded card.
    function cardForPaste(e) {
      const at = e.target && e.target.closest ? e.target.closest('.target-card') : null;
      if (at) { return at.getAttribute('data-id'); }
      const hovered = document.querySelector('.target-card:hover');
      if (hovered) { return hovered.getAttribute('data-id'); }
      const open = document.querySelectorAll('.target-card.open');
      return open.length === 1 ? open[0].getAttribute('data-id') : null;
    }
    document.addEventListener('paste', function (e) {
      const t = e.target;
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) { return; }
      const text = e.clipboardData ? e.clipboardData.getData('text') : '';
      const labels = text.split(/[\\s,;]+/).filter(Boolean);
      const id = labels.length ? cardForPaste(e) : null;
      if (!id) { return; }
      e.preventDefault();
      const known = {};
      (board.nodeOptions || []).forEach(function (n) { known[n] = true; });
      if (!labels.some(function (l) { return known[l]; })) {
        // The host never sees this paste, so the refusal is the webview's own.
        setLocalTargetError(id, 'paste: no graph-node labels in the clipboard');
        return;
      }
      const values = chosenFor(cardById(id), 'suggested_nodes');
      const seen = {};
      values.forEach(function (v) { seen[v] = true; });
      const added = [];
      labels.forEach(function (l) { if (known[l] && !seen[l]) { seen[l] = true; added.push(l); } });
      setLocalTargetError(id, '');
      if (!added.length) { return; }
      vscode.postMessage({ type: 'target-list-save', targetId: id, field: 'suggested_nodes', values: values.concat(added) });
    });
    // Flush a repaint the text-input guard deferred. Delayed past the click that
    // caused the blur so the rebuilt DOM never eats that click's target.
    ['board', 'doneSection'].forEach(function (id) {
      document.getElementById(id).addEventListener('focusout', function () {
        setTimeout(function () {
          if (boardDirty && !OPSmartField.isEditing() && !boardHoldsText()) { renderBoard(); }
        }, 150);
      });
    });
    document.getElementById('pulseFilterBtn').onclick = function () { popoverOpen = !popoverOpen; renderPopover(); };
    document.getElementById('pulseSeeAll').onclick = function () { vscode.postMessage({ type: 'open-audit' }); };
    document.getElementById('sharingBtn').onclick = function () { vscode.postMessage({ type: 'open-sharing' }); };
    document.getElementById('helpBtn').onclick = function () { vscode.postMessage({ type: 'show-help' }); };
    document.getElementById('upgradeBtn').onclick = function () { vscode.postMessage({ type: 'upgrade-backend' }); };

    // Drag the handle between the feed and the board to resize the feed; the
    // chosen height persists per project (host workspaceState), like card order.
    (function () {
      const handle = document.getElementById('pulseResize');
      const pulseEl = document.getElementById('pulse');
      let dragging = false, startY = 0, startH = 0;
      handle.addEventListener('mousedown', function (e) {
        dragging = true; startY = e.clientY; startH = pulseEl.getBoundingClientRect().height;
        document.body.classList.add('row-resizing'); e.preventDefault();
      });
      document.addEventListener('mousemove', function (e) {
        if (!dragging) { return; }
        const max = Math.round(window.innerHeight * 0.7);
        const h = Math.max(60, Math.min(startH + (e.clientY - startY), max));
        pulseEl.style.height = h + 'px'; pulseEl.style.maxHeight = 'none';
      });
      document.addEventListener('mouseup', function () {
        if (!dragging) { return; }
        dragging = false; document.body.classList.remove('row-resizing');
        vscode.postMessage({ type: 'set-pulse-height', px: Math.round(pulseEl.getBoundingClientRect().height) });
      });
    })();


    // client-side heartbeat-loss detection (the daemon cannot report its death)
    setInterval(function () {
      const down = (Date.now() - lastAlive) > DAEMON_DOWN_MS;
      if (down !== daemonDown) { daemonDown = down; renderStrip(); anchorBoard(renderInbox); }
    }, 2000);

    vscode.postMessage({ type: 'ready' });
  </script>
</body>
</html>`;
}
