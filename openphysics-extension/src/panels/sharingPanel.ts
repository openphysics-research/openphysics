import { choiceSubject, compareHeldRecords, directoryFields, reviewVersions } from "../webview/sharing/review";
import { tokensCss } from "../webview/graph/tokens";
import { operationGlyph, sharingIcon } from "../webview/sharing/icons";
import { randomUUID } from "node:crypto";
import { readdir } from "node:fs/promises";
import * as vscode from "vscode";

import { BackendClient } from "../backendClient";
import { TypedEventRegistry } from "../api/typedEvents";
import { keyedListClientScript, keyedListStyles } from "../keyedListView";
import { listRowStyles } from "../listRowView";
import {
  acceptsAnswer,
  arrangeChoices,
  checkpointLabels,
  checkpointName,
  compareRecords,
  createdWithTexts,
  CHECKPOINT_ID_SHOWN,
  detachConfirmationMessage,
  fillText,
  noteChanges,
  noteMarks,
  openChoiceIds,
  operationName,
  ownProgress,
  progressLine,
  pushNoteFields,
  pushPreviewSummary,
  reconcileAnswers,
  SHARING_TEXT,
  SharingFocus,
  TRUST_POLICIES,
  trustRequest,
} from "../sharingModel";
import type {
  HealthResponse,
  SharingApplyResponse,
  SharingAudience,
  SharingContents,
  SharingUnitResponse,
  SharingWorkspaceUnitResponse,
  SharingCheckpointRow,
  SharingChoice,
  SharingDiffResponse,
  SharingDraft,
  SharingError,
  SharingNoteFields,
  SharingOrigin,
  SharingPreview,
  SharingPreviewChoiceResponse,
  SharingProgress,
  SharingProvenanceEntry,
  SharingPushAttempt,
  SharingPushed,
  SharingPushPreview,
  SharingScopeKey,
  SharingTrust,
} from "../types";
import {
  SHARING_SCRIPT_HELPERS,
  SharingInspectionPanel,
  type SharingInspectionColumn,
  type SharingInspectionView,
} from "./sharingInspectionPanel";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import { smartFieldKatexAssets, smartFieldScriptUri, smartFieldStyles } from "./smartField";
import { diffEntries, diffExcerpt, type DiffKind } from "../sharingDiff";
import { baseStyles, escapeHtml, nonce, webviewDistRoot, webviewDistUri } from "./shared";

/** What the inspection beside the panel is about, which a window reload
 *  reopens it on: a unit as an origin's checkpoint and the workspace hold it,
 *  or one member of its directory; or the contents a checkpoint lists. A
 *  choice's comparison is about a preview, which a reload does not keep. */
export type SharingInspectionSubject =
  | {
      kind: "unit";
      originId: string;
      checkpoint: string;
      family: string;
      id: string;
      name: string;
      member?: string;
      absentIncoming?: boolean;
      nativeSide?: string;
    }
  | { kind: "contents"; originId: string; checkpoint: string };

export interface SharingPanelDeps {
  context: vscode.ExtensionContext;
  clientProvider: () => Promise<BackendClient | undefined>;
  appendLine: (line: string) => void;
  /** Cadence of the progress poll. Overridden by tests that have no reason to
   *  wait out real seconds. */
  pollIntervalMs?: number;
  /** Records what the inspection is about, `undefined` where it is about
   *  nothing a reload can reopen. */
  rememberInspection?: (subject: SharingInspectionSubject | undefined) => void;
  /** Records the origin the panel shows. */
  rememberOrigin?: (originId: string | null) => void;
}

/** How often the panel reads `GET /sharing/origins/{origin_id}/progress` while
 *  a request of its own is open. */
const PROGRESS_POLL_INTERVAL_MS = 1000;

/** The one host-side operation in flight; every action waits on it. */
type Busy =
  | "add"
  | "rebind"
  | "detach"
  | "scope"
  | "pull_preview"
  | "move_base_preview"
  | "apply"
  | "push_preview"
  | "push"
  | "diff"
  | "restore"
  | "note"
  | null;

/** Where an action's outcome and progress line show: beside the control that
 *  started it. `top` is the toolbar's; a row of `checkpoints` carries the
 *  outcome of an action started from that row. */
type Zone = "top" | "origins" | "draft" | "push" | "note" | "preview" | "checkpoints";

/** An action's outcome, shown in its zone until the zone's next action or an
 *  update that replaces what it names: `stamp` is the state it describes,
 *  which an update compares with. `seq` tells a new outcome from one shown. */
interface Outcome {
  seq: number;
  row?: string;
  notice?: string;
  errors: string[];
  warnings: string[];
  stamp?: string;
}

interface HeldReviewSelection {
  side: string;
  role: string;
  sideName: string;
}

interface HomeComparison {
  checkpoint: string;
  workspace?: SharingDiffResponse;
  base?: SharingDiffResponse;
  errors: Partial<Record<"workspace" | "base", string>>;
  excerpt?: {name: string; payload: string; field?: string};
  excerptError?: string;
}

type DiffColumn = SharingInspectionColumn & {
  side: string; checkpoint: string; id: string; family: string; shape?: SharingUnitResponse["shape"];
};
interface DiffEvidence {
  family: string; id: string; kind: DiffKind; columns: DiffColumn[]; fields?: string[];
}

interface InspectionIntent {
  order: number;
  senderCurrent: () => boolean;
  generation?: number;
  reviewRevision: number;
  acknowledge?: (accepted: boolean) => void;
}

type Dispatch = "sent" | "cancelled" | { failed: unknown };

interface HeldReviewRead {
  dispatched: Promise<Dispatch>;
  loading: boolean;
  sides?: SharingPreviewChoiceResponse["sides"];
  error?: string;
  request: Promise<SharingPreviewChoiceResponse | undefined>;
}

/** The draft as an outcome describes it: written at `updated_at`, on its base. */
function draftStamp(draft: SharingDraft | null): string {
  return draft ? `${draft.updated_at}|${draft.base?.checkpoint_id ?? ""}` : "";
}

/** The attempt states that fence publication confirmation: while one attempt is
 *  in one of these states, confirmation of any other attempt of the origin is refused. */
const FENCED_STATES = new Set(["prepared", "objects_written", "published"]);

/** Workspace-state key: the collaborator name the last Push preview or note
 *  edit carried, offered again to both. */
const COLLABORATOR_NAME_KEY = "openphysics.sharing.collaboratorName";
const COLLABORATOR_NAMES_KEY = "openphysics.sharing.collaboratorNamesByOrigin";

const T = SHARING_TEXT;

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** The preview an apply's refusal answers with, to apply next. */
function refreshedPreview(result: SharingApplyResponse): SharingPreview | undefined {
  return !result.ok && "preview" in result ? result.preview : undefined;
}

function messages(errors: SharingError[] | undefined): string[] {
  return (errors ?? []).map((error) => String(error?.message ?? "")).filter(Boolean);
}

/** The alternate family accepted by a unit read for a paper or its note. */
function pairedPaperFamily(family: string, id: string): string | undefined {
  switch (family) {
    case "literature_entry": return "restricted_literature_entry";
    case "restricted_literature_entry": return "literature_entry";
    case "research_file":
    case "restricted_literature_file": {
      try {
        const unit = JSON.parse(id);
        if (Array.isArray(unit) && unit[0]?.kind === "paper_dir") {
          return family === "research_file" ? "restricted_literature_file" : "research_file";
        }
      } catch {
        // A non-file identity has no alternate note-file family.
      }
    }
  }
  return undefined;
}

/**
 * The sharing panel: an origin's checkpoint history and the operations on it.
 *
 * Lists the attached origins (`GET /sharing/origins`) with their folder
 * availability and last discovery; for the selected origin, its checkpoints
 * with their arrival states (`…/checkpoints`) and its draft (`…/draft`). From a
 * `complete` checkpoint the user prepares a Pull or a Move Base, answers the
 * preview's choices by their opaque ids, and applies it; a Pull preview, and
 * the already-covered answer an ordinary repeat Pull gets, prepare the Pull
 * again as a Revisit, the choice within a Pull that reopens the checkpoint's
 * recorded decisions. Every preview tells the user to make sure no agents are
 * running while the operation is performed, naming those running when it was
 * taken. The user prepares a Push, with the label and message its checkpoint's
 * note will carry, and confirms it; and runs a Diff against the workspace. Each
 * checkpoint shows its note, a field changed after the Push marked with who
 * changed it, and edits it under the remembered collaborator name. Attach,
 * create, detach and the scope selection are the bookkeeping writes.
 *
 * Every write answers in the `{ok}` family, and a refusal is rendered as the
 * route answered it. The three `sharing_*_changed` events each refetch the
 * part they name: the origins, the selected origin's checkpoints, its draft. A
 * new event stream's `hello` refetches all three, since a fresh stream
 * announces nothing that changed while no stream was open.
 */
export class SharingPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsSharing";

  protected readonly options: WebviewPanelOptions;

  private origins: SharingOrigin[] = [];
  private selected: string | null = null;
  private checkpoints: SharingCheckpointRow[] = [];
  private draft: SharingDraft | null = null;
  private loadErrors = { origins: "", checkpoints: "", draft: "" };
  /** The checkpoints an arrival item listed, marked in the history. */
  private highlight: string[] = [];
  /** A checkpoint's provenance entries, read when its row is expanded. */
  private provenance: Record<string, SharingProvenanceEntry[] | { error: string }> = {};
  private preview: SharingPreview | null = null;
  private reviewChoiceId: string | null = null;
  private reviewReadPreview: SharingPreview | null = null;
  private readonly reviewReads = new Map<string, HeldReviewRead>();
  /** The order the shown preview's choices keep while it is shown. */
  private choiceOrder: string[] = [];
  /** The choice answered last, beneath which the choices its answer raises go. */
  private lastAnswered: string | null = null;
  /** The shown preview's choices as the panel last arranged them, by id. */
  private shownChoices = new Map<string, SharingChoice>();
  /** Each choice that left the preview above the choice answered: it keeps its
   *  row, said no longer asked, until the preview is prepared again, applied
   *  or discarded. */
  private goneChoices = new Map<string, SharingChoice>();
  /** The notice a resolve reply gave the shown preview, kept through the
   *  resolutions that follow until the preview is prepared again, applied,
   *  discarded or left. */
  private carriedNotice: string | null = null;
  /** The user's answers to the shown preview, by choice id. */
  private answers: Record<string, string> = {};
  private previewDirty = false;
  /** The preview a resolve request is out for. */
  private resolving: SharingPreview | null = null;
  private answerRevision = 0;
  /** The daemon process that answered with the shown preview, as
   *  `<pid>:<port>`: a Pull or Move Base preview is held in that process's
   *  memory alone, and a resolution of it is answered by the same process. */
  private previewDaemon: string | undefined;
  /** Counts the panel's tracked requests: the latest one's poll names the stage. */
  private polls = 0;
  /** The already-covered answer to an ordinary Pull of the shown origin: the
   *  checkpoint, and the trust the Pull was asked under, which a Revisit of it
   *  is prepared under. */
  private covered: { checkpoint_id: string; trust: SharingTrust | undefined } | null = null;
  private pushPreview: SharingPushPreview | null = null;
  private pushInputRevision = 0;
  /** The label and message the shown Push preview carries into its note. */
  private pushNote: SharingNoteFields = {};
  private pushed: SharingPushed | null = null;
  /** Pushes that published, whatever origin was shown when they answered: the
   *  webview empties the Push dialog's label and message on each. */
  private pushesLanded = 0;
  private lastPushedOrigin: string | null = null;
  /** The attempt a refused Push confirmation carried. */
  private pushAttempt: SharingPushAttempt | null = null;
  /** Push attempts a refused confirmation left in their state, by origin, with
   *  the preview they were confirmed from: a retry of the same attempt is how
   *  the contract resumes one, so the retry outlives the origin leaving the view. */
  private kept = new Map<
    string,
    { preview: SharingPushPreview; attempt: SharingPushAttempt; note: SharingNoteFields }
  >();
  /** The note being edited: its checkpoint and the label and message the
   *  editor opened on, which an edit is compared with; `opened` counts the
   *  openings, so the webview fills the editor once per opening. */
  private noteEditing: { checkpoint_id: string; label: string; message: string; opened: number } | null =
    null;
  private noteOpenings = 0;
  private homeCheckpoint = "workspace";
  private summaryRevision = 0;
  private comparison: HomeComparison | null = null;
  private attentionRevision = 0;
  private reads = {origins: 0, checkpoints: 0, draft: 0, attempts: 0};
  private attentionIds: string[] | null = null;
  private diffRevision = 0;
  private diffSides: {left: string; right: string} | null = null;
  private diffEvidence: DiffEvidence | null = null;
  private selectedDiffUnit: Pick<DiffEvidence, "family" | "id" | "kind"> | null = null;
  private diffRefreshing = false;
  private evidenceRevision = 0;
  private diff: SharingDiffResponse | null = null;
  private attempts: SharingPushAttempt[] = [];
  private attemptsError = "";
  private contents: SharingContents | null = null;
  /** A Browse contents read out, or failed: the inspection shows it. */
  private browsing: { origin: string; checkpoint: string; loading: boolean; error?: string } | null = null;
  private inspecting = 0;
  private previewLineage = 0;
  private openIntents = 0;
  private assignedIntent = 0;
  private reviewRevision = 0;
  private refreshPending?: { generation: number; preview: SharingPreview };
  /** What the inspection shows, of `origin`: a choice's held versions and the
   *  fields it decides, or a unit read from a checkpoint beside the
   *  workspace's; `retired` once the preview shown no longer offers the
   *  choice. */
  private inspection: {
    origin: string; checkpoint: string; family: string; id: string; name: string; member?: string; absentIncoming?: boolean;
    nativeSide?: string;
    loading: boolean; incoming?: SharingUnitResponse; workspace?: SharingWorkspaceUnitResponse;
    previewId?: string; choiceId?: string; heldSelection?: HeldReviewSelection; kind?: string; fields?: string[]; sides?: SharingPreviewChoiceResponse["sides"];
    sidesPreviewId?: string; published?: boolean; focusSide?: string; lineage?: number;
    sideNames?: Record<string, string>; sideCheckpoints?: Record<string, string>;
    displayedHeading?: Pick<SharingInspectionView, "name" | "family" | "detail" | "checkpoint" | "checkpointId">;
    waiting?: boolean; pendingRead?: symbol;
    error?: string; workspaceError?: string; retired?: "choice" | "unit"; earlier?: boolean;
  } | null = null;
  /** The inspection view beside the panel, reused from one inspection to the next. */
  private readonly inspector: SharingInspectionPanel;
  /** Counts the inspections opened: each new one takes the focus. */
  private inspectionsOpened = 0;
  /** Counts the inspections the user closed: the webview hands the focus back
   *  to the control that opened each. */
  private focusReturns = 0;
  private busy: Busy = null;
  /** Where the running operation started: its outcome and progress line show there. */
  private running: { zone: Zone; row?: string } | null = null;
  /** The running request's own progress, as its origin's snapshot last named
   *  it; null while the snapshot is another client's operation, or none. */
  private progress: SharingProgress | null = null;
  /** Times the panel has been closed: a progress read the panel closed during
   *  names no stage. */
  private closes = 0;
  /** A focus asked for while an operation ran, applied once it settles, so the
   *  operation's answer lands on the origin it was started on. */
  private pendingFocus: SharingFocus | undefined;
  /** Each zone's last outcome, as the route answered the action it shows. */
  private outcomes: Partial<Record<Zone, Outcome>> = {};
  private outcomeSeq = 0;
  /** The outcomes of each origin not shown, by origin, kept to show again with it. */
  private keptOutcomes = new Map<string, Partial<Record<Zone, Outcome>>>();
  /** The outcomes the origin shown again kept, until its reads tell which of
   *  them still describe its state. */
  private returning: Partial<Record<Zone, Outcome>> = {};

  constructor(
    private readonly deps: SharingPanelDeps,
    private readonly registry: TypedEventRegistry
  ) {
    super();
    this.options = {
      viewType: SharingPanel.viewType,
      title: T.panelTitle,
      localResourceRoots: [webviewDistRoot(deps.context)],
      viewColumn: vscode.ViewColumn.Active,
    };
    this.inspector = new SharingInspectionPanel({
      onMessage: (message, sender) => this.handleInspectionMessage(message, sender),
      onClosed: () => this.inspectionClosed(),
    });
  }

  protected attachSubscriptions(): Array<() => void> {
    const subscriptions = [
      this.registry.subscribe("sharing_origins_changed", () => this.onOriginsChanged()),
      this.registry.subscribe("sharing_checkpoints_changed", () => this.onCheckpointsChanged()),
      this.registry.subscribe("sharing_draft_changed", () => this.onDraftChanged()),
      this.registry.subscribe("attention_changed", async () => {
        await this.loadAttention();
        this.postState();
      }),
      ...(["briefs_changed", "changes_changed", "cluster_graph_changed", "guidance_changed", "layout_changed",
           "nodes_changed", "settings_changed", "state_changed", "targets_changed"] as const).map(event =>
        this.registry.subscribe(event, () => this.refreshComparisons(true))),
      this.registry.subscribe("hello", () => this.reload()),
    ];
    if (vscode.workspace.workspaceFolders?.length) {
      const watcher = vscode.workspace.createFileSystemWatcher("**/*");
      let pending: ReturnType<typeof setTimeout> | undefined;
      const changed = (uri: vscode.Uri) => {
        if (this.homeCheckpoint === "workspace" && ![this.diffSides?.left, this.diffSides?.right].includes("workspace")) return;
        const file = vscode.workspace.asRelativePath(uri, false);
        // Daemon revisions already cover database writes; materialization and logs
        // can be written by the comparison read itself.
        if (/(?:^|\/)(?:\.git|node_modules)(?:\/|$)/.test(file) ||
            /(?:^|\/)\.openphysics\/(?:graph\.db(?:-|$)|sharing\/|logs\/)/.test(file)) return;
        clearTimeout(pending);
        pending = setTimeout(() => { void this.refreshComparisons(true).catch(error => this.handleError(error)); }, 200);
      };
      watcher.onDidCreate(changed);
      watcher.onDidChange(changed);
      watcher.onDidDelete(changed);
      subscriptions.push(() => { clearTimeout(pending); watcher.dispose(); });
    }
    return subscriptions;
  }

  /** A closed panel names no stage: one reopened while its request runs shows
   *  the working line until the poll reads the request's stage again. */
  protected onPanelDisposed(): void {
    this.closes += 1;
    this.progress = null;
  }

  /** Open (or reveal) the panel; a focus selects its origin and marks the
   *  checkpoints it lists. A focus asked for while an operation runs waits for
   *  it to settle. */
  async open(focus: SharingFocus = {}): Promise<void> {
    this.ensurePanel();
    if (focus.originId && this.busy) {
      this.pendingFocus = focus;
      this.postState();
      return;
    }
    this.applyFocus(focus);
    await this.reload();
  }

  private applyFocus(focus: SharingFocus): void {
    if (!focus.originId) {
      return;
    }
    if (focus.originId !== this.selected) {
      this.switchOrigin(focus.originId);
    }
    this.highlight = [...(focus.checkpoints ?? [])];
  }

  /** Refetch every part: the origins, then the selected origin's history and draft. */
  async reload(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    await this.checkDaemon();
    this.provenance = {};
    await this.loadOrigins();
    await Promise.all([this.loadCheckpoints(), this.loadDraft(), this.loadAttempts(), this.loadAttention()]);
    this.postState();
    await this.refreshComparisons();
  }

  // ---- SSE: each event refetches the part it names ------------------------

  private async onOriginsChanged(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    const before = this.selectedOrigin();
    await this.loadOrigins();
    const after = this.selectedOrigin();
    if (this.selected !== (before?.origin_id ?? null)) {
      // The shown origin went away (detached elsewhere): the selection moved.
      await Promise.all([this.loadCheckpoints(), this.loadDraft(), this.loadAttempts(), this.loadAttention()]);
    } else if (after && before && after.available !== before.available) {
      // Its folder came or went: the history is readable, or no longer is.
      await this.loadCheckpoints();
    }
    this.postState();
    if (after?.origin_id !== before?.origin_id || after?.available !== before?.available) await this.refreshComparisons();
  }

  private async onCheckpointsChanged(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    this.provenance = {};
    await this.loadCheckpoints();
    this.postState();
    await this.refreshComparisons();
  }

  private async onDraftChanged(): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    await this.loadDraft();
    this.postState();
    await this.refreshComparisons();
  }

  // ---- reads ---------------------------------------------------------------

  /** Whether the shown preview's answers are being resolved. A request out for
   *  a preview no longer shown — discarded, or of an origin left — holds
   *  nothing up. */
  private get resolvingAnswers(): boolean {
    return this.resolving !== null && this.resolving === this.preview;
  }

  /** Show a preview, or none, that no resolve reply gave: the notice a resolve
   *  carried goes with the preview it explained. */
  private show(preview: SharingPreview | null, sameLineage = false): void {
    const previous = this.preview;
    if (!preview || previous?.origin_id !== preview.origin_id || previous.operation !== preview.operation ||
        previous.checkpoint_id !== preview.checkpoint_id || previous.revisit !== preview.revisit) {
      this.reviewChoiceId = null;
    }
    if (!sameLineage) this.previewLineage++;
    this.preview = preview;
    this.followInspection();
    this.carriedNotice = null;
    this.previewDaemon = undefined;
    this.goneChoices.clear();
    this.lastAnswered = null;
    if (!preview) {
      this.choiceOrder = [];
    }
  }

  /** Record the daemon process that answered with the shown preview, read
   *  once its answer is in. */
  private async noteDaemon(preview: SharingPreview): Promise<void> {
    const daemon = await this.daemonIdentity();
    if (this.preview === preview) {
      this.previewDaemon = daemon;
    }
  }

  /** The daemon process answering now, as `GET /health` names it; undefined
   *  where none answers or it names none. */
  private async daemonIdentity(): Promise<string | undefined> {
    const client = await this.deps.clientProvider();
    if (!client) {
      return undefined;
    }
    try {
      const health: HealthResponse = await client.health();
      return health.pid === undefined ? undefined : `${health.pid}:${health.port ?? ""}`;
    } catch {
      return undefined;
    }
  }

  /** Have the daemon drop a preview the panel no longer shows, so it holds
   *  nothing for it. */
  private release(preview: SharingPreview | null | undefined): void {
    if (!preview) {
      return;
    }
    void (async () => {
      try {
        const client = await this.deps.clientProvider();
        await client?.discardSharingPreview(
          preview.origin_id, preview.operation, preview.preview_id
        );
      } catch {
        // A preview the daemon did not drop gives way to newer ones in time.
      }
    })();
  }

  /** A held preview lives in one daemon process's memory: when another process
   *  answers than the one that answered with the shown preview, the preview
   *  went with the one that held it, and the panel says so rather than offer an
   *  Apply the daemon would refuse. */
  private async checkDaemon(): Promise<void> {
    const lost = this.preview;
    const held = this.previewDaemon;
    if (!lost || held === undefined) {
      return;
    }
    const daemon = await this.daemonIdentity();
    if (daemon === undefined || daemon === held || this.preview !== lost) {
      return;
    }
    // The process answering may hold it after all; it answers a discard of one
    // it does not hold as not discarded.
    this.release(lost);
    this.show(null);
    this.answers = {};
    this.previewDirty = false;
    this.say("preview", {
      notice: fillText(T.previewLost, {
        operation: operationName(lost.operation),
        checkpoint: this.checkpointText(lost.checkpoint_id),
      }),
    });
  }

  /** A checkpoint of the shown origin as the panel names it: by its note's
   *  label, as the history lists it, beside its first characters. */
  private checkpointText(checkpointId: string): string {
    const row = this.checkpoints.find((item) => item.checkpoint_id === checkpointId);
    return checkpointName(checkpointId, row?.note?.label);
  }

  /** Show an action's outcome in its zone, replacing the one shown there. */
  private say(
    zone: Zone,
    outcome: { notice?: string; errors?: string[]; warnings?: string[]; row?: string; stamp?: string }
  ): void {
    if (zone === "preview") this.reviewRevision++;
    this.outcomes[zone] = {
      seq: ++this.outcomeSeq,
      errors: outcome.errors ?? [],
      warnings: outcome.warnings ?? [],
      ...(outcome.notice ? { notice: outcome.notice } : {}),
      ...(outcome.row !== undefined ? { row: outcome.row } : {}),
      ...(outcome.stamp !== undefined ? { stamp: outcome.stamp } : {}),
    };
  }

  /** Show refusals in the zone of the running operation, on its row where it
   *  started from one. */
  private refuse(errors: string[]): void {
    const where = this.running ?? { zone: "top" as Zone };
    this.say(where.zone, { errors, row: where.row });
  }

  /** Clear each outcome whose stamp the state it describes no longer matches. */
  private settleOutcomes(zones: Zone[], stamp: string): void {
    for (const zone of zones) {
      const outcome = this.outcomes[zone];
      if (outcome?.stamp !== undefined && outcome.stamp !== stamp) {
        delete this.outcomes[zone];
      }
    }
  }

  /** Show again each outcome the origin shown again kept in `zones` whose
   *  stamp the state just read still matches, as `stamp` reads it for that
   *  outcome; one with no stamp stands until its zone's next action. */
  private settleReturning(zones: Zone[], stamp: (outcome: Outcome) => string | undefined): void {
    for (const zone of zones) {
      const outcome = this.returning[zone];
      if (!outcome) {
        continue;
      }
      delete this.returning[zone];
      if (!this.outcomes[zone] && (outcome.stamp === undefined || outcome.stamp === stamp(outcome))) {
        this.outcomes[zone] = outcome;
      }
    }
  }

  private selectedOrigin(): SharingOrigin | undefined {
    return this.origins.find((origin) => origin.origin_id === this.selected);
  }

  /** Select an origin, setting aside what belonged to the one shown before:
   *  its zones' outcomes are kept to show again with it, and the origin shown
   *  takes back its own. */
  private switchOrigin(originId: string | null): void {
    const left = this.selected;
    this.selected = originId;
    this.deps.rememberOrigin?.(originId);
    this.checkpoints = [];
    this.draft = null;
    this.loadErrors.checkpoints = "";
    this.loadErrors.draft = "";
    this.highlight = [];
    this.provenance = {};
    this.release(this.preview);
    this.show(null);
    this.answers = {};
    this.previewDirty = false;
    this.covered = null;
    const kept = originId ? this.kept.get(originId) : undefined;
    this.pushPreview = kept?.preview ?? null;
    this.pushNote = kept?.note ?? {};
    this.pushAttempt = kept?.attempt ?? null;
    this.pushed = null;
    this.summaryRevision++;
    this.diffRevision++;
    this.diffRefreshing = false;
    this.homeCheckpoint = "workspace";
    this.comparison = null;
    this.attentionIds = null;
    this.diffEvidence = null;
    this.diff = null;
    this.diffSides = null;
    this.selectedDiffUnit = null;
    // A unit's inspection of the origin shown stays; a choice's comparison
    // goes with its preview, and any inspection of another origin goes.
    const inspected = this.inspectedOrigin();
    if (inspected !== null && (this.inspection?.choiceId || inspected !== originId)) {
      this.closeInspection();
    }
    this.attempts = [];
    this.attemptsError = "";
    this.noteEditing = null;
    // The toolbar's and the origin list's outcomes describe every origin; each
    // zone's other outcome goes with the origin it describes.
    const { top, origins, ...zones } = this.outcomes;
    const leaving = { ...this.returning, ...zones };
    if (left !== null) {
      if (Object.keys(leaving).length) {
        this.keptOutcomes.set(left, leaving);
      } else {
        this.keptOutcomes.delete(left);
      }
    }
    this.outcomes = { ...(top ? { top } : {}), ...(origins ? { origins } : {}) };
    this.returning = (originId !== null && this.keptOutcomes.get(originId)) || {};
    if (originId !== null) {
      this.keptOutcomes.delete(originId);
    }
  }

  /** The origin the inspection beside the panel belongs to, or null where it
   *  shows nothing. */
  private inspectedOrigin(): string | null {
    return this.inspection?.origin ?? this.browsing?.origin ?? this.contents?.origin_id ?? null;
  }

  /** Close the inspection beside the panel and forget what it showed. */
  private closeInspection(): void {
    this.assignedIntent = this.openIntents;
    this.contents = null;
    this.inspection = null;
    this.browsing = null;
    this.inspecting += 1;
    this.deps.rememberInspection?.(undefined);
    this.inspector.close();
  }

  /** Whether the origin's kept attempt holds the publication fence, which
   *  refuses the confirmation of any other Push of that origin. */
  private fenced(originId: string | null): boolean {
    const kept = originId ? this.kept.get(originId) : undefined;
    return (kept !== undefined && FENCED_STATES.has(kept.attempt.state)) ||
      (originId === this.selected && this.attempts.some(attempt => FENCED_STATES.has(attempt.state)));
  }

  private async loadOrigins(): Promise<void> {
    const revision = ++this.reads.origins;
    const client = await this.deps.clientProvider();
    if (revision !== this.reads.origins) return;
    if (!client) {
      this.loadErrors.origins = T.engineDown;
      return;
    }
    try {
      const origins = await client.sharingOrigins();
      if (revision !== this.reads.origins) return;
      this.origins = origins;
      this.loadErrors.origins = "";
      this.settleOutcomes(["top", "origins"], this.originsStamp());
      for (const originId of [...this.kept.keys()]) {
        if (!this.origins.some((origin) => origin.origin_id === originId)) {
          this.kept.delete(originId);
        }
      }
      for (const originId of [...this.keptOutcomes.keys()]) {
        if (!this.origins.some((origin) => origin.origin_id === originId)) {
          this.keptOutcomes.delete(originId);
        }
      }
    } catch (error) {
      if (revision !== this.reads.origins) return;
      this.loadErrors.origins = errorText(error);
      this.deps.appendLine(`Sharing panel: origins read failed: ${this.loadErrors.origins}`);
      return;
    }
    if (!this.selectedOrigin()) {
      this.switchOrigin(this.origins[0]?.origin_id ?? null);
    }
  }

  private async loadCheckpoints(): Promise<void> {
    const revision = ++this.reads.checkpoints;
    const originId = this.selected;
    const current = () => this.selected === originId && this.reads.checkpoints === revision;
    const client = await this.deps.clientProvider();
    if (!current()) return;
    if (!originId) {
      this.checkpoints = [];
      return;
    }
    if (!client) {
      // The rows last read stay, marked as not read now: an engine that is not
      // connected says nothing of what the origin holds.
      this.loadErrors.checkpoints = T.engineDown;
      return;
    }
    try {
      const listing = await client.sharingCheckpoints(originId);
      if (current()) {
        this.checkpoints = listing.checkpoints;
        this.loadErrors.checkpoints = "";
        const row = this.outcomes.checkpoints?.row;
        if (row !== undefined) {
          this.settleOutcomes(["checkpoints"], this.rowStamp(row));
        }
        this.settleReturning(["checkpoints", "note"], (outcome) =>
          outcome.row === undefined ? undefined : this.rowStamp(outcome.row));
      }
    } catch (error) {
      if (current()) {
        // An origin whose folder does not hold it is refused as unavailable;
        // the rows last read are not that origin's history now.
        this.checkpoints = [];
        this.loadErrors.checkpoints = errorText(error);
      }
    }
  }

  private async loadDraft(): Promise<void> {
    const revision = ++this.reads.draft;
    const originId = this.selected;
    const current = () => this.selected === originId && this.reads.draft === revision;
    const client = await this.deps.clientProvider();
    if (!current()) return;
    if (!originId) {
      this.draft = null;
      return;
    }
    if (!client) {
      this.loadErrors.draft = T.engineDown;
      return;
    }
    try {
      const draft = await client.sharingDraft(originId);
      if (current()) {
        if (this.draft && draftStamp(this.draft) !== draftStamp(draft)) this.retirePushPreview();
        this.draft = draft;
        this.loadErrors.draft = "";
        this.settleOutcomes(["draft", "push", "preview"], draftStamp(draft));
        this.settleReturning(["draft", "push", "preview"], () => draftStamp(draft));
      }
    } catch (error) {
      if (current()) {
        this.draft = null;
        this.loadErrors.draft = errorText(error);
      }
    }
  }

  /** The attached origins as an outcome of attaching or detaching describes them. */
  private originsStamp(): string {
    return this.origins.map((origin) => origin.origin_id).sort().join(",");
  }

  /** A history row as an outcome on it describes it: its note. */
  private rowStamp(checkpointId: string): string {
    const row = this.checkpoints.find((item) => item.checkpoint_id === checkpointId);
    return row ? JSON.stringify(row.note ?? null) : "";
  }

  private async loadAttempts(): Promise<void> {
    const revision = ++this.reads.attempts;
    const originId = this.selected;
    const current = () => this.selected === originId && this.reads.attempts === revision;
    const client = await this.deps.clientProvider();
    if (!current()) return;
    if (!originId || !client) { return; }
    try {
      const attempts = await client.sharingPushAttempts(originId);
      if (current()) { this.attempts = attempts; this.attemptsError = ""; }
    } catch (error) {
      if (current()) { this.attemptsError = errorText(error); }
    }
  }

  private postState(): void {
    const preview = this.preview;
    // Once the latest answers have resolved, the daemon says which choices are
    // open: a conflicting answer leaves its choice unresolved. Until then the
    // choices the user has answered show as answered.
    const settled = !this.previewDirty && !this.resolvingAnswers;
    this.followInspection();
    this.arrangeChoices(preview);
    const reviewChoice = this.reviewChoiceState(preview, settled);
    this.post("state", {
      origins: this.origins,
      selected: this.selected,
      checkpoints: this.checkpoints,
      draft: this.draft,
      loadErrors: this.loadErrors,
      highlight: this.highlight,
      provenance: this.provenance,
      preview,
      reviewInteractive: !!preview && this.interactive(preview, this.previewLineage),
      reviewChoice,
      answers: this.answers,
      previewDirty: this.previewDirty,
      resolvingAnswers: this.resolvingAnswers,
      open: preview ? (settled ? [...preview.unresolved] : openChoiceIds(preview, this.answers)) : [],
      choiceOrder: this.choiceOrder,
      goneChoices: Object.fromEntries(this.goneChoices),
      covered: this.covered,
      pushPreview: this.pushPreview,
      pushNote: this.pushNote,
      pushFenced: this.fenced(this.selected),
      pushSummary: this.pushPreview ? pushPreviewSummary(this.pushPreview) : null,
      pushed: this.pushed,
      pushesLanded: this.pushesLanded,
      lastPushedOrigin: this.lastPushedOrigin,
      pushAttempt: this.pushAttempt,
      diff: this.diff,
      diffEvidence: this.diffEvidence,
      diffRefreshing: this.diffRefreshing,
      comparison: this.comparison,
      attentionIds: this.attentionIds,
      attempts: this.attempts,
      attemptsError: this.attemptsError,
      busy: this.busy,
      running: this.running,
      progressLine:
        (this.busy || this.resolvingAnswers) && this.progress ? progressLine(this.progress) : null,
      outcomes: this.outcomes,
      collaboratorName: this.collaboratorName(),
      noteMarks: noteMarks(this.checkpoints),
      createdWith: createdWithTexts(this.checkpoints),
      checkpointLabels: checkpointLabels(this.checkpoints),
      noteEditing: this.noteEditing,
      focusReturn: this.focusReturns,
    });
  }

  /** The order the shown preview's choices keep: a choice that left the plan
   *  above the choice answered keeps its row as no longer asked, one that left
   *  below it goes. */
  private arrangeChoices(preview: SharingPreview | null): void {
    if (!preview) {
      this.choiceOrder = [];
      this.goneChoices.clear();
      this.shownChoices.clear();
      return;
    }
    const offered = new Set(preview.choices.map((choice) => choice.choice_id));
    for (const id of offered) {
      this.goneChoices.delete(id);
    }
    const arranged = arrangeChoices(this.choiceOrder, preview, this.lastAnswered, new Set(this.goneChoices.keys()));
    for (const id of arranged) {
      const left = this.shownChoices.get(id);
      if (!offered.has(id) && !this.goneChoices.has(id) && left) {
        this.goneChoices.set(id, left);
      }
    }
    this.choiceOrder = arranged.filter((id) => offered.has(id) || this.goneChoices.has(id));
    this.shownChoices = new Map(preview.choices.map((choice) => [choice.choice_id, choice]));
  }

  private collaboratorName(): string {
    const names = this.deps.context.workspaceState.get<Record<string, string>>(COLLABORATOR_NAMES_KEY) ?? {};
    return (this.selected && names[this.selected]) ?? this.deps.context.workspaceState.get<string>(COLLABORATOR_NAME_KEY) ?? "";
  }

  private async rememberCollaborator(originId: string, name: string): Promise<void> {
    const names = this.deps.context.workspaceState.get<Record<string, string>>(COLLABORATOR_NAMES_KEY) ?? {};
    await this.deps.context.workspaceState.update(COLLABORATOR_NAMES_KEY, { ...names, [originId]: name });
  }

  private retirePushPreview(): void {
    this.pushInputRevision += 1;
    // Confirmed attempts remain available for recovery by ID.
    this.pushPreview = null;
    this.pushNote = {};
    if (this.selected) this.kept.delete(this.selected);
  }

  // ---- messages ------------------------------------------------------------

  protected async handleMessage(message: any, sender: () => boolean): Promise<void> {
    if (["inspect_choice", "inspect_ref", "inspect_side", "inspect_unit", "browse"].includes(message?.type)) {
      const intent = this.newIntent(sender);
      if (typeof message.actionToken === "string") {
        intent.acknowledge = accepted => {
          if (sender()) this.post("inspection_action", { token: message.actionToken, accepted });
        };
      }
      try {
        await this.handleOpen(message, intent);
      } finally {
        intent.acknowledge?.(false);
      }
      return;
    }
    switch (message?.type) {
      case "refresh":
        await this.reload();
        return;
      case "select_origin":
        await this.selectOrigin(String(message.originId ?? ""));
        return;
      case "rebind":
        await this.rebindOrigin(String(message.originId ?? ""));
        return;
      case "add_share_folder":
        await this.addShareFolder();
        return;
      case "detach":
        await this.detach(String(message.originId ?? ""));
        return;
      case "set_scope":
        await this.setScope(message.scope);
        return;
      case "pull_preview":
        await this.prepare("pull", String(message.checkpoint ?? ""), message.revisit === true, undefined, "checkpoints");
        return;
      case "move_base_preview":
        await this.prepare("move_base", String(message.checkpoint ?? ""), false, undefined, "checkpoints");
        return;
      case "prepare_policy": {
        // The shown preview, prepared again under the trust policy chosen.
        const preview = this.preview;
        const trust = trustRequest(message.policy, message.preferSource);
        if (preview && trust) {
          await this.prepare(preview.operation, preview.checkpoint_id, preview.revisit, trust, "preview");
        }
        return;
      }
      case "revisit":
        await this.revisit();
        return;
      case "answer":
        await this.answer(String(message.choiceId ?? ""), String(message.answer ?? ""));
        return;
      case "resolve_answers":
        await this.resolveAnswers();
        return;
      case "apply":
        await this.apply();
        return;
      case "discard_preview":
        if (this.busy) { return; }
        this.release(this.preview);
        this.show(null);
        this.answers = {};
        this.previewDirty = false;
        this.covered = null;
        delete this.outcomes.preview;
        this.postState();
        return;
      case "push_preview":
        await this.preparePush(
          String(message.collaboratorName ?? ""),
          pushNoteFields(message.label, message.message)
        );
        return;
      case "push_confirm":
        await this.confirmPush(String(message.attemptId ?? ""));
        return;
      case "push_inputs_changed":
      case "cancel_push_preview":
        this.retirePushPreview();
        this.postState();
        return;
      case "set_collaborator_name": {
        const originId = String(message.originId ?? "");
        if (!originId || originId !== this.selected) return;
        const name = String(message.name ?? "").trim();
        if (name !== this.collaboratorName()) this.retirePushPreview();
        await this.rememberCollaborator(originId, name);
        this.postState();
        return;
      }
      case "diff":
        await this.runDiff(String(message.left ?? "workspace"), String(message.right ?? message.checkpoint ?? ""));
        return;
      case "select_checkpoint":
        await this.selectCheckpoint(String(message.checkpoint ?? "workspace"));
        return;
      case "inspect_diff_entry":
        await this.selectDiffEntry(String(message.left), String(message.right), String(message.family), String(message.id), String(message.state));
        return;
      case "close_diff":
        this.diffRevision++;
        this.diffRefreshing = false;
        this.diffEvidence = null;
        this.diff = null;
        this.diffSides = null;
        this.selectedDiffUnit = null;
        this.postState();
        if (this.homeCheckpoint !== "workspace") await this.selectCheckpoint(this.homeCheckpoint);
        return;
      case "select_review_choice": {
        const id = String(message.choiceId ?? "");
        if (this.preview?.preview_id === message.previewId && this.preview?.choices.some((choice) => choice.choice_id === id)) {
          this.reviewChoiceId = id;
          if (message.retry === true && this.reviewReads.get(id)?.error) { this.reviewReads.delete(id); }
          this.postState();
        }
        return;
      }
      case "copy_checkpoint_id": {
        const row = this.checkpoints.find(item => item.checkpoint_id === message.checkpoint);
        if (row) {
          try {
            await vscode.env.clipboard.writeText(row.checkpoint_id);
            vscode.window.setStatusBarMessage(T.checkpointIdCopied, 3000);
          } catch (error) {
            this.deps.appendLine(errorText(error));
          }
        }
        return;
      }
      case "restore":
        await this.restore(String(message.checkpoint ?? ""));
        return;
      case "retry_push":
        await this.retryPush(String(message.attemptId ?? ""));
        return;
      case "inspect":
        await this.inspect(String(message.checkpoint ?? ""));
        return;
      case "edit_note":
        this.openNote(String(message.checkpoint ?? ""));
        return;
      case "cancel_note":
        this.noteEditing = null;
        this.postState();
        return;
      case "save_note":
        await this.saveNote(
          String(message.checkpoint ?? ""),
          String(message.collaboratorName ?? ""),
          { label: String(message.label ?? ""), message: String(message.message ?? "") }
        );
        return;
      default:
        return;
    }
  }

  private newIntent(senderCurrent = () => true, generation?: number): InspectionIntent {
    return { order: ++this.openIntents, reviewRevision: this.reviewRevision, senderCurrent, generation };
  }

  private ownsIntent(intent: InspectionIntent): boolean {
    return intent.order > this.assignedIntent && intent.senderCurrent()
      && (intent.generation === undefined || intent.generation === this.inspecting);
  }

  private assignIntent(intent: InspectionIntent): boolean {
    if (!this.ownsIntent(intent)) return false;
    this.assignedIntent = intent.order;
    intent.acknowledge?.(true);
    intent.acknowledge = undefined;
    return true;
  }

  private interactive(preview: SharingPreview, lineage: number, generation?: number): boolean {
    return this.preview === preview && this.previewLineage === lineage && !this.busy
      && !this.previewDirty && !this.resolvingAnswers && (generation === undefined || generation === this.inspecting);
  }

  private async handleOpen(message: any, intent: InspectionIntent): Promise<void> {
    const { family, id, name, side, member } = message;
    switch (message.type) {
      case "inspect_ref":
      case "inspect_choice": {
        const preview = this.preview;
        if (!preview || preview.preview_id !== message.previewId || !this.interactive(preview, this.previewLineage)) return;
        if (message.type === "inspect_choice") {
          if (member !== undefined) return;
          const selection = typeof side === "string" && typeof message.role === "string"
            ? {side, role: message.role, sideName: this.sideText(side)} : undefined;
          await this.readChoice(preview, String(message.choiceId ?? ""), intent, selection);
        } else if (typeof family === "string" && family && typeof id === "string" && id) {
          const published = message.published === true;
          const choice = !published && this.choiceOrder.map(key => this.shownChoices.get(key))
            .find(row => row?.unit.family === family && row.unit.id === id);
          if (choice) await this.readChoice(preview, choice.choice_id, intent, undefined, side, name);
          else await this.readPreviewUnit(preview, family, id, name, published, intent, side);
        }
        return;
      }
      case "inspect_side":
        await this.inspectNative(String(side ?? ""), String(family ?? ""), String(id ?? ""), name, member, intent);
        return;
      case "inspect_unit":
        await this.inspectUnit(this.selected, String(message.checkpoint ?? ""), String(family ?? ""), String(id ?? ""),
          undefined, message.absentIncoming === true, name, intent);
        return;
      case "browse":
        await this.browse(String(message.checkpoint ?? ""), this.selected, intent);
    }
  }

  private async handleInspectionMessage(message: any, sender: () => boolean): Promise<void> {
    const intent = this.newIntent(sender, message.generation);
    if (message.generation !== this.inspecting) return;
    const reading = this.inspection;
    const origin = this.inspectedOrigin();
    const {type, family, id, name, member} = message;
    if (reading?.previewId) {
      const preview = this.preview;
      if (!preview || !this.heldLinksEnabled() || message.previewId !== reading.sidesPreviewId) return;
      if (type === "inspect_preview_ref" && message.published === reading.published && family && id) {
        await this.readPreviewUnit(preview, family, id, name, reading.published!, intent);
      } else if (type === "browse") {
        const view = this.inspectionView();
        if (view?.browseAvailable) await this.browse(view.checkpointId, origin, intent);
      }
      return;
    }
    if (type === "browse") {
      const view = this.inspectionView();
      if (view && !view.loading && !view.contents && view.browseAvailable !== false) await this.browse(view.checkpointId, origin, intent);
    } else if (type === "inspect_unit" && (reading || this.contents)) {
      if (reading?.nativeSide) await this.inspectNative(reading.nativeSide, family, id, name, undefined, intent);
      else await this.inspectUnit(origin, reading?.checkpoint ?? this.contents!.checkpoint_id, family, id, undefined, false, name, intent);
    } else if (type === "inspect_member" && reading && typeof member === "string") {
      if (reading.nativeSide) await this.inspectNative(reading.nativeSide, reading.family, reading.id, reading.name, member, intent);
      else await this.inspectUnit(origin, reading.checkpoint, reading.family, reading.id, member, false, reading.name, intent);
    }
  }

  /** The inspection a window reload found open, reopened on what it was
   *  about; one about nothing a reload keeps closes. */
  async reopenInspection(subject: SharingInspectionSubject | undefined): Promise<void> {
    if (subject && this.selected !== null && this.selected !== subject.originId) {
      // The panel shows another origin, which the inspection is not of.
      this.closeInspection();
    } else if (subject?.kind === "unit") {
      if (subject.nativeSide) {
        await this.inspectNative(subject.nativeSide, subject.family, subject.id, subject.name, subject.member);
      } else {
        await this.inspectUnit(subject.originId, subject.checkpoint, subject.family, subject.id,
          subject.member, subject.absentIncoming === true, subject.name);
      }
    } else if (subject?.kind === "contents") {
      await this.browse(subject.checkpoint, subject.originId);
    } else {
      this.closeInspection();
    }
  }

  /** The inspection beside the panel, which a window reload hands back. */
  get inspectionPanel(): SharingInspectionPanel {
    return this.inspector;
  }

  /** The user closed the inspection: the panel takes the focus back, and its
   *  webview gives it to the control that opened the inspection. */
  private inspectionClosed(): void {
    this.assignedIntent = this.openIntents;
    this.inspecting += 1;
    this.inspection = null;
    this.contents = null;
    this.browsing = null;
    this.deps.rememberInspection?.(undefined);
    if (!this.hasPanel) {
      return;
    }
    this.focusReturns += 1;
    this.ensurePanel();
    this.postState();
  }

  protected handleError(error: unknown): void {
    const text = errorText(error);
    this.deps.appendLine(`Sharing panel error: ${text}`);
    this.refuse([text]);
    void this.finish();
  }

  /** Start one operation from `zone`, on `row` where it starts from a history
   *  row: nothing else runs meanwhile, and that zone's last outcome gives way
   *  to this one's. Answers false while another is running. */
  private begin(busy: Exclude<Busy, null>, zone: Zone, row?: string): boolean {
    if (this.busy || this.resolvingAnswers) {
      // What the webview changed in asking, a scope box ticked among them,
      // returns to what the panel holds.
      this.postState();
      return false;
    }
    if (zone === "preview") this.reviewRevision++;
    this.busy = busy;
    this.running = row === undefined ? { zone } : { zone, row };
    // A stage shown before belongs to an earlier request, such as a resolution
    // whose preview was set aside.
    this.progress = null;
    delete this.outcomes[zone];
    delete this.returning[zone];
    this.postState();
    return true;
  }

  /** Settle the running operation, then take a focus asked for meanwhile. The
   *  operation's outcome stays; what belonged to its origin goes with it. */
  private async finish(): Promise<void> {
    this.busy = null;
    this.running = null;
    this.progress = null;
    const focus = this.pendingFocus;
    this.pendingFocus = undefined;
    if (focus) {
      this.applyFocus(focus);
      await this.reload();
      return;
    }
    await this.loadAttempts();
    this.postState();
  }

  /**
   * Poll the origin's progress snapshot while one of the panel's requests is
   * open, modelled on the Literature panel's import poll. The working line
   * names the stage only where the snapshot is this request's own; another
   * client's operation, or none, leaves the working line alone. `stop` ends the
   * poll when the request answers.
   */
  private pollProgress(
    client: BackendClient,
    originId: string,
    requestId: string,
    owner: number
  ): { stop(): void } {
    let stopped = false;
    const interval = this.deps.pollIntervalMs ?? PROGRESS_POLL_INTERVAL_MS;
    const loop = async () => {
      while (!stopped) {
        await new Promise((resolve) => {
          const timer = setTimeout(resolve, interval);
          (timer as unknown as { unref?: () => void }).unref?.();
        });
        if (stopped) {
          return;
        }
        if (!this.hasPanel) {
          // A closed panel reads nothing; the request runs on, and the panel
          // opened again shows its stage from the next read.
          continue;
        }
        const closes = this.closes;
        let snapshot: SharingProgress;
        try {
          snapshot = await client.sharingProgress(originId);
        } catch {
          continue;
        }
        if (stopped) {
          return;
        }
        if (this.closes !== closes) {
          // The panel closed while the read was out.
          continue;
        }
        if (this.polls !== owner) {
          // A later request of the panel's names the stage now.
          return;
        }
        const own = ownProgress(snapshot, requestId);
        const before = this.progress ? progressLine(this.progress) : null;
        const after = own ? progressLine(own) : null;
        this.progress = own;
        if (before !== after) {
          this.postState();
        }
      }
    };
    void loop();
    return {
      stop: () => {
        stopped = true;
      },
    };
  }

  /** Run one request of the panel's own under a fresh request id, polling its
   *  origin's progress while it is open. */
  private async tracked<T>(
    client: BackendClient,
    originId: string,
    request: (requestId: string) => Promise<T>
  ): Promise<T> {
    const requestId = randomUUID();
    const owner = ++this.polls;
    // The stage a superseded request named is not this one's.
    this.progress = null;
    const polling = this.pollProgress(client, originId, requestId, owner);
    try {
      return await request(requestId);
    } finally {
      polling.stop();
      if (this.polls === owner) {
        this.progress = null;
      }
    }
  }

  /** The client, or the engine-down refusal shown in its place. */
  private async clientOrRefuse(): Promise<BackendClient | undefined> {
    const client = await this.deps.clientProvider();
    if (!client) {
      this.refuse([T.engineDown]);
    }
    return client;
  }

  private async selectOrigin(originId: string): Promise<void> {
    if (!originId || originId === this.selected || this.busy) {
      return;
    }
    if (!this.origins.some((origin) => origin.origin_id === originId)) {
      return;
    }
    this.switchOrigin(originId);
    this.postState();
    await Promise.all([this.loadCheckpoints(), this.loadDraft(), this.loadAttempts(), this.loadAttention()]);
    this.postState();
  }

  private async rebindOrigin(originId: string): Promise<void> {
    if (this.busy || this.resolvingAnswers) {
      return;
    }
    const picked = await vscode.window.showOpenDialog({
      canSelectFiles: false,
      canSelectFolders: true,
      canSelectMany: false,
      openLabel: T.locateOpenLabel,
      title: T.locateDialogTitle,
    });
    if (!picked?.length || !this.begin("rebind", "origins")) {
      return;
    }
    try {
      const client = await this.clientOrRefuse();
      if (client) {
        const result = await client.rebindSharingOrigin(originId, picked[0].fsPath);
        if (result.ok) {
          await this.adoptWrittenOrigin(result.origin, result.draft);
          this.say("origins", { notice: fillText(T.attached, { label: result.origin.label }), stamp: this.originsStamp() });
        } else {
          this.refuse(messages(result.errors));
        }
      }
    } catch (error) {
      this.refuse([errorText(error)]);
    }
    await this.finish();
  }

  private async addShareFolder(): Promise<void> {
    if (this.busy || this.resolvingAnswers) {
      return;
    }
    const picked = await vscode.window.showOpenDialog({
      canSelectFiles: false,
      canSelectFolders: true,
      canSelectMany: false,
      openLabel: T.addFolderOpenLabel,
      title: T.addFolderDialogTitle,
    });
    if (!picked?.length || !this.begin("add", "top")) {
      return;
    }
    try {
      const client = await this.clientOrRefuse();
      if (!client) {
        return;
      }
      const folder = picked[0].fsPath;
      // Reading the directory keeps missing/unreadable folders as errors and
      // detects every identity entry, including a broken symlink. The backend
      // validates existing identities; only an absent entry opens creation.
      const existing = (await readdir(folder)).includes("openphysics-origin.json");
      let result;
      if (existing) {
        result = await client.attachSharingOrigin(folder);
      } else {
        const label = await vscode.window.showInputBox({
          title: T.createSetupTitle,
          prompt: T.createLabelPrompt,
        });
        if (!label?.trim()) {
          return;
        }
        const audiences: SharingAudience[] = ["personal", "collaborators"];
        const audience = await vscode.window.showQuickPick(audiences, {
          title: T.createSetupTitle,
          placeHolder: T.createAudiencePrompt,
        });
        if (audience !== "personal" && audience !== "collaborators") {
          return;
        }
        result = await client.createSharingOrigin({ folder, label: label.trim(), audience });
      }
      if (result.ok) {
        await this.adoptWrittenOrigin(result.origin, result.draft);
        this.say("top", {
          notice: fillText(existing ? T.attached : T.created, { label: result.origin.label }),
          stamp: this.originsStamp(),
        });
      } else {
        this.refuse(messages(result.errors));
      }
    } catch (error) {
      this.refuse([errorText(error)]);
    } finally {
      await this.finish();
    }
  }

  /** Show the origin a create or attach answered, with the draft it carried. */
  private async adoptWrittenOrigin(origin: SharingOrigin, draft: SharingDraft): Promise<void> {
    if (origin.origin_id !== this.selected) {
      this.switchOrigin(origin.origin_id);
    }
    await this.loadOrigins();
    if (!this.origins.some((row) => row.origin_id === origin.origin_id)) {
      this.origins = [...this.origins, origin];
    }
    this.draft = draft;
    await this.loadCheckpoints();
  }

  /** Detach, confirmed first like the target delete. The answer's warnings name
   *  each checkpoint published but no longer recorded; the origin whose view
   *  would carry them is gone, so they are put to the user the same way. */
  private async detach(originId: string): Promise<void> {
    const origin = this.origins.find((row) => row.origin_id === originId);
    if (!origin || this.busy) {
      return;
    }
    const confirm = await vscode.window.showWarningMessage(
      detachConfirmationMessage(origin),
      { modal: true },
      T.detachButton
    );
    if (confirm !== T.detachButton || !this.begin("detach", "origins")) {
      return;
    }
    try {
      const client = await this.clientOrRefuse();
      if (client) {
        const result = await client.detachSharingOrigin(originId);
        if (result.ok) {
          const warnings = (result.warnings ?? []).map((warning) => warning.message);
          this.origins = this.origins.filter((row) => row.origin_id !== originId);
          this.kept.delete(originId);
          if (this.selected === originId) {
            this.switchOrigin(null);
          }
          await this.loadOrigins();
          await Promise.all([this.loadCheckpoints(), this.loadDraft(), this.loadAttempts(), this.loadAttention()]);
          this.say("origins", {
            notice: fillText(T.detached, { label: origin.label }),
            warnings,
            stamp: this.originsStamp(),
          });
          if (warnings.length) {
            void vscode.window.showWarningMessage(warnings.join("\n\n"), { modal: true });
          }
        } else {
          this.refuse(messages(result.errors));
        }
      }
    } catch (error) {
      this.refuse([errorText(error)]);
    }
    await this.finish();
  }

  private async setScope(scope: unknown): Promise<void> {
    const originId = this.selected;
    if (!originId || !Array.isArray(scope)) {
      return;
    }
    const keys = scope.map(String) as SharingScopeKey[];
    if (!this.begin("scope", "draft")) {
      return;
    }
    try {
      const client = await this.clientOrRefuse();
      if (client) {
        const result = await client.selectSharingScope(originId, keys);
        if (result.ok) {
          if (this.selected === originId) {
            this.draft = result.draft;
            this.retirePushPreview();
          }
        } else {
          // The checkbox flipped in the webview; the repost renders the draft's
          // own selection, which the refusal left as it was.
          this.say("draft", { errors: messages(result.errors), stamp: draftStamp(this.draft) });
        }
      }
    } catch (error) {
      this.refuse([errorText(error)]);
    }
    await this.finish();
  }

  /** Prepare a Pull, a Revisit or a Move Base of one checkpoint, under the
   *  trust policy given, or the route's default, from the checkpoint's history
   *  row or from the preview shown. */
  private async prepare(
    operation: "pull" | "move_base",
    checkpoint: string,
    revisit: boolean,
    trust: SharingTrust | undefined,
    from: "checkpoints" | "preview"
  ): Promise<void> {
    const originId = this.selected;
    if (!originId || !checkpoint) {
      return;
    }
    const busy = operation === "pull" ? "pull_preview" : "move_base_preview";
    if (!this.begin(busy, from, from === "checkpoints" ? checkpoint : undefined)) {
      return;
    }
    try {
      const client = await this.clientOrRefuse();
      if (client) {
        const result = await this.tracked(client, originId, (requestId) =>
          operation === "pull"
            ? client.previewSharingPull(originId, checkpoint, revisit, trust ?? {}, requestId)
            : client.previewSharingMoveBase(originId, checkpoint, trust ?? {}, requestId)
        );
        // A preview answers onto the origin it was prepared for, and only
        // while that origin is the one shown (it can leave the view when it is
        // detached elsewhere).
        const shown = this.selected === originId;
        if (!result.ok) {
          this.refuse(messages(result.errors));
        } else if ("noop" in result && result.noop) {
          // The already-covered answer says it in the preview's place.
          if (shown) {
            this.release(this.preview);
            this.show(null);
            this.answers = {};
            this.covered = { checkpoint_id: checkpoint, trust };
            delete this.outcomes.preview;
          }
        } else {
          const { ok: _ok, ...preview } = result as { ok: true } & SharingPreview;
          if (shown) {
            this.release(this.preview);
            this.show(preview);
            this.choiceOrder = [];
            this.lastAnswered = null;
            this.answers = {};
            this.previewDirty = false;
            this.covered = null;
            delete this.outcomes.preview;
            await this.noteDaemon(preview);
          } else {
            this.release(preview);
          }
        }
      }
    } catch (error) {
      this.refuse([errorText(error)]);
    }
    await this.finish();
  }

  /** Prepare the shown Pull again as a Revisit: the Pull preview's checkpoint,
   *  or the already-covered answer's, under the trust it was prepared under.
   *  Nothing else prepares a Revisit. */
  private async revisit(): Promise<void> {
    const preview = this.preview;
    if (preview) {
      if (preview.operation === "pull" && !preview.revisit) {
        const trust = trustRequest(preview.trust_policy, preview.prefer_source);
        await this.prepare("pull", preview.checkpoint_id, true, trust, "preview");
      }
      return;
    }
    const covered = this.covered;
    if (covered) {
      await this.prepare("pull", covered.checkpoint_id, true, covered.trust, "preview");
    }
  }

  /** Record an answer by its opaque choice id; an empty answer withdraws it. */
  private async answer(choiceId: string, answer: string): Promise<void> {
    // Disabled controls do not retract messages already queued by the webview.
    // Apply and other operations own the displayed answers until they settle.
    if (this.busy) { return; }
    const choice = this.preview?.choices.find((row) => row.choice_id === choiceId);
    if (!choice) {
      return;
    }
    if (!answer.trim()) {
      delete this.answers[choiceId];
    } else if (acceptsAnswer(choice, answer)) {
      this.answers[choiceId] = choice.kind === "label" ? answer.trim() : answer;
    } else {
      return;
    }
    this.lastAnswered = choiceId;
    // The answer is the preview zone's next action. A choice's comparison
    // stands while it resolves, and follows the preview it answers with.
    delete this.outcomes.preview;
    this.reviewRevision++;
    this.answerRevision += 1;
    this.previewDirty = true;
    this.postState();
    await this.resolveAnswers();
  }

  /** Serialize server resolutions while answers remain editable. A reply for
   * older answers cannot make Apply available; the latest answers resolve
   * against its new preview id next. A discard or an origin switch leaves the
   * request to answer nothing: its reply is not shown and the preview it holds
   * is dropped. */
  private async resolveAnswers(): Promise<void> {
    if (this.busy || this.resolvingAnswers || !this.preview || !this.previewDirty) {
      return;
    }
    let preview: SharingPreview = this.preview;
    this.reviewRevision++;
    this.resolving = preview;
    delete this.outcomes.preview;
    this.postState();
    try {
      while (this.preview === preview && this.previewDirty) {
        const revision = this.answerRevision;
        const sent = { ...this.answers };
        const client = await this.deps.clientProvider();
        // A discard, origin switch or newer answer can arrive while acquiring
        // the client. Only send the latest answer map of the preview shown.
        if (this.preview !== preview) { return; }
        if (this.answerRevision !== revision) { continue; }
        if (this.busy) { return; }
        if (!client) { this.say("preview", { errors: [T.engineDown] }); return; }
        const asked = preview;
        const result = await this.tracked(client, asked.origin_id, (requestId) =>
          client.resolveSharingPreview(
            asked.origin_id, asked.operation, asked.preview_id, sent, requestId
          )
        );
        if (this.preview !== asked) {
          if (result.ok && !("noop" in result)) { this.release(result); }
          return;
        }
        if (!result.ok) {
          this.say("preview", { errors: messages(result.errors) });
          return;
        }
        if ("noop" in result) {
          this.show(null);
          this.answers = {};
          this.previewDirty = false;
          this.covered = {
            checkpoint_id: asked.checkpoint_id,
            trust: trustRequest(asked.trust_policy, asked.prefer_source),
          };
          return;
        }
        const { ok: _ok, ...reply } = result;
        // A rebuild over moved inputs says so; the notice stays with the
        // preview through the resolutions that follow it.
        this.carriedNotice = reply.notice ?? this.carriedNotice;
        const resolved: SharingPreview = { ...reply, notice: this.carriedNotice };
        this.preview = resolved;
        this.resolving = resolved;
        this.followInspection();
        preview = resolved;
        if (this.answerRevision === revision) {
          this.answers = resolved.answers ?? reconcileAnswers(this.answers, resolved);
          this.previewDirty = false;
        } else {
          // The user answered again while the request was out. An answer it
          // carried that has not changed since takes the reply's verdict, so
          // one the daemon dropped is not sent again; an answer given since
          // goes with the next request.
          const choices = new Map(resolved.choices.map(choice => [choice.choice_id, choice]));
          this.answers = Object.fromEntries(Object.entries(this.answers).filter(([id, value]) => {
            if (sent[id] === value) {
              return resolved.answers?.[id] === value;
            }
            const choice = choices.get(id);
            return choice !== undefined && acceptsAnswer(choice, value);
          }));
        }
        this.postState();
      }
    } catch (error) {
      if (this.preview === preview) { this.say("preview", { errors: [errorText(error)] }); }
    } finally {
      if (this.resolving === preview) { this.resolving = null; }
      this.postState();
    }
  }

  private async apply(): Promise<void> {
    const preview = this.preview;
    if (!preview || this.previewDirty || this.resolvingAnswers || !this.begin("apply", "preview")) {
      return;
    }
    const revision = this.answerRevision;
    const visible = new Set(preview.choices.map(choice => choice.choice_id));
    const choices = Object.fromEntries(Object.entries(this.answers).filter(([id]) => visible.has(id)));
    const current = () => this.busy === "apply" && this.preview === preview &&
      this.selected === preview.origin_id && this.answerRevision === revision &&
      !this.previewDirty && !this.resolvingAnswers;
    try {
      const client = await this.deps.clientProvider();
      if (!current()) { return; }
      if (!client) { this.say("preview", { errors: [T.engineDown] }); return; }
      const send = (loadModified: boolean) =>
        this.tracked(client, preview.origin_id, (requestId) =>
          preview.operation === "move_base"
            ? client.applySharingMoveBase(
                preview.origin_id, preview.preview_id, choices, requestId, loadModified
              )
            : client.applySharingPull(
                preview.origin_id, preview.preview_id, choices, requestId, loadModified
              )
        );
      let result = await send(false);
      if (!current()) { this.release(refreshedPreview(result)); return; }
      if (!result.ok && "database_modified" in result && result.database_modified) {
        // The checkpoint's database was changed outside OpenPhysics: the user
        // is asked, and a yes sends the same request again with the answer,
        // which answers that request alone (ruling R63). The preview stays
        // held either way.
        const answer = await vscode.window.showWarningMessage(
          messages(result.errors).join("\n\n"),
          { modal: true },
          T.loadModified
        );
        if (!current()) { return; }
        if (answer !== T.loadModified) {
          this.say("preview", {
            notice: fillText(T.notLoaded, {
              operation: operationName(preview.operation),
              checkpoint: this.checkpointText(preview.checkpoint_id),
            }),
          });
          return;
        }
        result = await send(true);
        if (!current()) { this.release(refreshedPreview(result)); return; }
      }
      const shown = this.selected === preview.origin_id && this.preview === preview;
      if (!result.ok) {
        this.say("preview", { errors: messages(result.errors) });
        if (result.preview && shown) {
          // The inputs moved, or the answers left a choice unresolved: the
          // preview to apply next replaces the shown one under its fresh id,
          // keeping the answers it kept, with any choice they raised.
          this.answers = reconcileAnswers(this.answers, result.preview);
          this.show(result.preview, true);
          await this.noteDaemon(result.preview);
        }
      } else if ("noop" in result && result.noop) {
        // The already-covered answer says it in the preview's place.
        if (shown) {
          this.show(null);
          this.answers = {};
          this.covered = {
            checkpoint_id: preview.checkpoint_id,
            trust: trustRequest(preview.trust_policy, preview.prefer_source),
          };
        }
      } else if ("applied" in result && result.applied) {
        if (shown) {
          this.show(null);
          this.answers = {};
        }
        if (this.selected === result.origin_id) {
          this.draft = result.draft;
          this.say("preview", {
            notice: fillText(T.applied, {
              operation: operationName(preview.operation),
              checkpoint: this.checkpointText(result.checkpoint_id),
            }),
            warnings: (result.warnings ?? []).map((warning) => warning.message),
            stamp: draftStamp(result.draft),
          });
        }
      }
    } catch (error) {
      if (current()) { this.say("preview", { errors: [errorText(error)] }); }
    } finally {
      await this.finish();
    }
  }

  /** Prepare a Push, with the label and message its checkpoint's note will
   *  carry; not while the origin's kept attempt holds the fence, whose retry is
   *  then the one Push the origin can confirm. */
  private async preparePush(collaboratorName: string, note: SharingNoteFields): Promise<void> {
    const originId = this.selected;
    const name = collaboratorName.trim();
    if (!originId || !name || this.fenced(originId) || !this.begin("push_preview", "push")) {
      return;
    }
    const revision = this.pushInputRevision;
    try {
      await this.rememberCollaborator(originId, name);
      const client = await this.clientOrRefuse();
      if (client) {
        const result = await this.tracked(client, originId, (requestId) =>
          client.previewSharingPush(originId, name, undefined, note, requestId)
        );
        if (!result.ok) {
          this.refuse(messages(result.errors));
        } else {
          this.kept.delete(originId);
          if (this.selected === originId && revision === this.pushInputRevision) {
            this.pushPreview = result;
            this.pushNote = note;
            this.pushed = null;
            this.pushAttempt = null;
          }
        }
      }
    } catch (error) {
      this.refuse([errorText(error)]);
    }
    await this.finish();
  }

  /** Publish exactly the attempt the in-panel sheet describes. */
  private async confirmPush(attemptId: string): Promise<void> {
    const preview = this.pushPreview;
    const note = this.pushNote;
    if (!preview || attemptId !== preview.attempt_id || this.busy || this.resolvingAnswers) {
      return;
    }
    if (!this.begin("push", "push")) {
      return;
    }
    try {
      const client = await this.clientOrRefuse();
      if (client) {
        const result = await this.tracked(client, preview.origin_id, (requestId) =>
          client.confirmSharingPush(preview.origin_id, preview.attempt_id, requestId)
        );
        const shown = this.selected === preview.origin_id;
        if (result.ok) {
          this.kept.delete(preview.origin_id);
          this.pushesLanded += 1;
          this.lastPushedOrigin = preview.origin_id;
          if (shown) {
            this.pushed = result;
            this.pushPreview = null;
            this.pushNote = {};
            this.pushAttempt = null;
            this.draft = result.draft;
            this.say("push", {
              notice: fillText(T.pushedTitle, { checkpoint: checkpointName(result.checkpoint_id, note.label) }),
              stamp: draftStamp(result.draft),
            });
            // The history lists the checkpoint the Push wrote now, rather than
            // at the discovery watcher's next pass.
            await this.loadCheckpoints();
          }
        } else {
          this.refuse(messages(result.errors));
          // An abandoned attempt cannot be confirmed again; a fresh Push preview
          // prepares another. One kept in its state stays for a retry, kept by
          // its origin while the origin is attached: a detach drops its attempts.
          const attempt = result.attempt ?? null;
          const attached = this.origins.some((origin) => origin.origin_id === preview.origin_id);
          if (attached && attempt && attempt.state !== "abandoned") {
            this.kept.set(preview.origin_id, { preview, attempt, note });
          } else {
            this.kept.delete(preview.origin_id);
          }
          if (shown) {
            this.pushAttempt = attempt;
            if (!attempt || attempt.state === "abandoned") {
              this.pushPreview = null;
              this.pushNote = {};
            }
          }
        }
      }
    } catch (error) {
      this.refuse([errorText(error)]);
    }
    await this.finish();
  }

  /** Open the note editor on one checkpoint's note as the history shows it. */
  private openNote(checkpoint: string): void {
    const row = this.checkpoints.find((item) => item.checkpoint_id === checkpoint);
    if (!row) {
      return;
    }
    this.noteEditing = {
      checkpoint_id: checkpoint,
      label: row.note?.label ?? "",
      message: row.note?.message ?? "",
      opened: ++this.noteOpenings,
    };
    this.postState();
  }

  /** Save the note being edited: only the fields that differ from what the
   *  editor opened on, under the collaborator name given, which is remembered
   *  as a Push preview's is. An edit that changes nothing closes the editor. */
  private async saveNote(
    checkpoint: string,
    collaboratorName: string,
    typed: { label: string; message: string }
  ): Promise<void> {
    const editing = this.noteEditing;
    const originId = this.selected;
    const name = collaboratorName.trim();
    if (!editing || !originId || editing.checkpoint_id !== checkpoint || !name) {
      return;
    }
    const fields = noteChanges(editing, typed);
    if (Object.keys(fields).length === 0) {
      this.noteEditing = null;
      this.postState();
      return;
    }
    if (!this.begin("note", "note")) {
      return;
    }
    try {
      await this.rememberCollaborator(originId, name);
      const client = await this.clientOrRefuse();
      if (client) {
        const result = await client.setSharingNote(originId, checkpoint, name, fields);
        if (!result.ok) {
          this.refuse(messages(result.errors));
        } else if (this.selected === originId) {
          this.checkpoints = this.checkpoints.map((row) =>
            row.checkpoint_id === result.checkpoint_id ? { ...row, note: result.note } : row
          );
          if (this.noteEditing === editing) {
            this.noteEditing = null;
          }
          // The editor closes: the outcome shows on the row whose note it saved.
          this.say("checkpoints", {
            row: checkpoint,
            notice: fillText(T.noteSaved, { checkpoint: this.checkpointText(checkpoint) }),
            stamp: this.rowStamp(checkpoint),
          });
        }
      }
    } catch (error) {
      this.refuse([errorText(error)]);
    }
    await this.finish();
  }

  /** Resolve only sides of the shown origin. The server owns comparison coverage. */
  private diffSide(value: string): string | undefined {
    if (value === "workspace") return value;
    const origin = this.selected;
    const id = origin && value.startsWith(origin + ":") ? value.slice(origin.length + 1) : value;
    return origin && this.checkpoints.some(row => row.checkpoint_id === id && row.arrival === "complete")
      ? origin + ":" + id : undefined;
  }

  private async loadAttention(): Promise<void> {
    const revision = ++this.attentionRevision;
    const origin = this.selected;
    if (!origin) return;
    try {
      const client = await this.deps.clientProvider();
      if (!client) return;
      const inbox = await client.attention();
      if (this.selected !== origin || revision !== this.attentionRevision) return;
      this.attentionIds = [...new Set(inbox.items.flatMap(item => {
        if (item.type !== "sharing_arrival" || item.deep_link.origin_id !== origin || !Array.isArray(item.meta.checkpoints)) return [];
        return item.meta.checkpoints.flatMap(row => typeof row?.checkpoint_id === "string" ? [row.checkpoint_id as string] : []);
      }))];
    } catch {
      if (revision === this.attentionRevision) this.attentionIds = null;
    }
  }

  private readSide(client: BackendClient, side: string, family: string, id: string, member?: string) {
    if (side === "workspace") return member === undefined
      ? client.sharingWorkspaceUnit(family, id) : client.sharingWorkspaceUnit(family, id, member);
    const [origin, checkpoint] = side.split(":");
    return member === undefined
      ? client.sharingUnit(origin, checkpoint, family, id) : client.sharingUnit(origin, checkpoint, family, id, member);
  }

  private async selectCheckpoint(checkpoint: string, workspaceOnly = false): Promise<void> {
    const origin = this.selected;
    const revision = ++this.summaryRevision;
    const retained = workspaceOnly && this.comparison?.checkpoint === checkpoint ? this.comparison : null;
    this.homeCheckpoint = checkpoint;
    this.comparison = null;
    const row = this.checkpoints.find(item => item.checkpoint_id === checkpoint);
    if (!origin || !row || !this.selectedOrigin()?.available || this.loadErrors.checkpoints) return;
    const target = origin + ":" + checkpoint;
    const client = await this.deps.clientProvider();
    if (!client || revision !== this.summaryRevision) return;
    const current = () => revision === this.summaryRevision && origin === this.selected;
    const summary: HomeComparison = {
      checkpoint, errors: retained?.errors.base ? {base: retained.errors.base} : {},
      base: retained?.base, excerpt: retained?.excerpt, excerptError: retained?.excerptError,
    };
    this.comparison = summary;
    const compare = async (key: "base" | "workspace", left: string) => {
      try {
        const diff = await client.sharingDiff(left, target);
        if (!current()) return;
        summary[key] = diff;
        this.postState();
        if (key !== "base") return;
        const first = diffEntries(diff)[0];
        if (!first) return;
        const side = first.kind === "removed" ? "left" : "right";
        const ref = first.entry[side === "left" ? "left_unit" : "right_unit"];
        const unit = await this.readSide(client, diff[side], ref?.family ?? first.entry.family, ref?.id ?? first.id);
        if (!current()) return;
        summary.excerpt = diffExcerpt(unit, first.entry);
      } catch (error) {
        if (current()) {
          if (summary[key]) summary.excerptError = errorText(error);
          else summary.errors[key] = errorText(error);
        }
      }
      if (current()) this.postState();
    };
    const manifest = this.inspect(checkpoint);
    const compareBase = async () => {
      // Daemons predating the compact listing still identify the base on the
      // single verified manifest. Only the checkpoint on screen needs this read.
      let edges = row.source_edges;
      if (edges === undefined) {
        await manifest;
        if (!current()) return;
        const sources = this.provenance[checkpoint];
        edges = Array.isArray(sources) ? sources : null;
      }
      const base = edges?.find(edge => edge.order === 0 || edge.adopted_scope != null)?.source;
      if (!retained?.base && base && this.diffSide(base)) await compare("base", origin + ":" + base);
    };
    this.postState();
    const jobs = [manifest];
    if (row.arrival === "complete") jobs.push(compare("workspace", "workspace"), compareBase());
    await Promise.all(jobs);
  }

  private async refreshComparisons(workspaceOnly = false): Promise<void> {
    const diff = this.diffSides;
    const jobs: Promise<void>[] = [];
    if (!diff && this.homeCheckpoint !== "workspace") jobs.push(this.selectCheckpoint(this.homeCheckpoint, workspaceOnly));
    if (diff && (!workspaceOnly || diff.left === "workspace" || diff.right === "workspace")) {
      jobs.push(this.readDiff(diff.left, diff.right));
    }
    await Promise.all(jobs);
  }

  private async readDiff(left: string, right: string, requestId?: string, provided?: BackendClient): Promise<void> {
    const revision = ++this.diffRevision;
    const origin = this.selected;
    if (this.diffSides?.left !== left || this.diffSides.right !== right) this.selectedDiffUnit = null;
    this.diffSides = {left, right};
    this.diffRefreshing = true;
    this.evidenceRevision++;
    this.diffEvidence = null;
    this.postState();
    try {
      const client = provided ?? await this.deps.clientProvider();
      if (!client) throw new Error(T.engineDown);
      const result = await client.sharingDiff(left, right, requestId);
      if (revision === this.diffRevision && origin === this.selected) {
        this.diffRefreshing = false;
        this.diff = result;
        const previous = this.selectedDiffUnit;
        if (previous) {
          this.selectedDiffUnit = null;
          await this.selectDiffEntry(result.left, result.right, previous.family, previous.id, previous.kind);
        }
        this.postState();
      }
    } catch (error) {
      if (revision === this.diffRevision && origin === this.selected) {
        this.diffRefreshing = false;
        this.diff = null;
        this.diffSides = null;
        this.selectedDiffUnit = null;
        this.refuse([errorText(error)]);
        this.postState();
      }
    }
  }

  private async runDiff(left: string, right: string): Promise<void> {
    const a = this.diffSide(left), b = this.diffSide(right);
    const origin = this.selected;
    if (!origin || !a || !b || a === b) return;
    const row = (b === "workspace" ? a : b).split(":")[1];
    if (!this.begin("diff", "checkpoints", row)) return;
    try {
      const client = await this.clientOrRefuse();
      if (client && origin === this.selected) await this.tracked(client, origin, requestId => this.readDiff(a, b, requestId, client));
    } finally {
      await this.finish();
    }
  }

  /** Fetch only the versions actually present, including pre-alignment native identities. */
  private async selectDiffEntry(left: string, right: string, family: string, id: string, kind: string): Promise<void> {
    const a = this.diffSide(left), b = this.diffSide(right);
    if (!a || !b) return;
    const diff = [this.diff, this.comparison?.workspace, this.comparison?.base].find(d => d?.left === a && d.right === b);
    const item = diff && diffEntries(diff).find(e => e.entry.family === family && e.id === id && e.kind === kind);
    if (!diff || !item || this.diffRefreshing) return;
    this.diff = diff;
    this.diffSides = {left: a, right: b};
    const revision = ++this.evidenceRevision;
    this.selectedDiffUnit = {family, id, kind: item.kind};
    this.diffEvidence = {...this.selectedDiffUnit, columns: []};
    this.postState();
    const client = await this.deps.clientProvider();
    const columns = await Promise.all((["left", "right"] as const).map(async pos => {
      const side = diff[pos];
      const native = item.entry[pos === "left" ? "left_unit" : "right_unit"];
      const ref = native ?? {family, id};
      const heading = side === "workspace" ? T.currentWorkspace : this.sideText(side);
      const column: DiffColumn = {side, title: heading, family: ref.family, id: ref.id, checkpoint: side.split(":").pop()!};
      if (pos === "left" && kind === "added" || pos === "right" && kind === "removed") {
        column.absent = T.absentSide;
      } else {
        try {
          if (!client) throw new Error(T.engineDown);
          const unit = await this.readSide(client, side, ref.family, ref.id);
          Object.assign(column, {shape: unit.shape, content: unit.content, references: unit.references ?? []});
          if (unit.database_modified) column.databaseWarning = unit.database_warning || T.databaseModified;
        } catch (error) { column.error = errorText(error); }
      }
      return column;
    }));
    if (this.diff === diff && revision === this.evidenceRevision) {
      this.diffEvidence = {family, id, kind: item.kind, columns, fields: item.entry.fields};
      this.postState();
    }
  }

  /** Read the selected checkpoint's verified provenance, keeping successful reads
   * until a new history generation arrives. */
  private async inspect(checkpoint: string): Promise<void> {
    const originId = this.selected;
    if (!originId || !checkpoint || Array.isArray(this.provenance[checkpoint])) {
      return;
    }
    const cache = this.provenance;
    const client = await this.deps.clientProvider();
    if (!client) return;
    try {
      const read = await client.sharingCheckpoint(originId, checkpoint);
      if (cache === this.provenance && this.selected === originId) {
        this.provenance[checkpoint] = read.manifest?.provenance ?? {error: "Manifest unavailable."};
      }
    } catch (error) {
      if (cache === this.provenance && this.selected === originId) {
        this.provenance[checkpoint] = { error: errorText(error) };
      }
    }
    this.postState();
  }

  /** Share one held read between the inline review and the inspector. */
  private readHeldChoice(preview: SharingPreview, choiceId: string): HeldReviewRead {
    if (this.reviewReadPreview !== preview) {
      this.reviewReads.clear();
      this.reviewReadPreview = preview;
    }
    const cached = this.reviewReads.get(choiceId);
    if (cached) return cached;
    let dispatch!: (result: Dispatch) => void;
    const dispatched = new Promise<Dispatch>(resolve => { dispatch = resolve; });
    const lineage = this.previewLineage;
    const request = (async () => {
      let client;
      try {
        client = await this.deps.clientProvider();
        if (!client) throw new Error(T.engineDown);
      } catch (failed) {
        dispatch({ failed });
        throw failed;
      }
      if (!this.interactive(preview, lineage)) {
        dispatch("cancelled");
        return undefined;
      }
      dispatch("sent");
      return client.sharingPreviewChoice(preview.origin_id, preview.operation, preview.preview_id, choiceId);
    })();
    const read: HeldReviewRead = { loading: true, request, dispatched };
    this.reviewReads.set(choiceId, read);
    void request.then(result => {
      if (result) read.sides = result.sides;
      else if (this.reviewReads.get(choiceId) === read) this.reviewReads.delete(choiceId);
    }, error => {
      read.error = errorText(error);
    }).then(() => {
      read.loading = false;
      if (this.preview === preview && this.reviewChoiceId === choiceId) this.postState();
    });
    return read;
  }

  private reviewChoiceState(preview: SharingPreview | null, settled: boolean) {
    if (!preview) {
      this.reviewReadPreview = null;
      this.reviewReads.clear();
      return null;
    }
    const active = new Map(preview.choices.map((choice) => [choice.choice_id, choice]));
    const previous = this.reviewChoiceId;
    if (!previous || (!active.has(previous) && !this.goneChoices.has(previous))) {
      this.reviewChoiceId = this.choiceOrder.find((id) => preview.unresolved.includes(id))
        ?? this.choiceOrder.find((id) => active.has(id)) ?? null;
    }
    const id = this.reviewChoiceId;
    if (!id) return null;
    const choice = active.get(id);
    if (!choice) return { id, gone: true };
    if (!settled) return { id };
    const current = this.reviewReadPreview === preview ? this.reviewReads.get(id) : undefined;
    const read = current ?? (this.interactive(preview, this.previewLineage) ? this.readHeldChoice(preview, id) : undefined);
    return { id, loading: read?.loading ?? true, sides: read?.sides, error: read?.error };
  }

  private async readChoice(
    preview: SharingPreview, choiceId: string, intent?: InspectionIntent, selection?: HeldReviewSelection, focusSide?: string, referenceName?: string,
  ): Promise<void> {
    const choice = preview.choices.find(row => row.choice_id === choiceId);
    if (!choice) return;
    const previous = intent ? null : this.inspection;
    if (intent && this.reviewReadPreview === preview && this.reviewReads.get(choiceId)?.error) this.reviewReads.delete(choiceId);
    const heldSelection = selection ?? previous?.heldSelection;
    const subject = choiceSubject(choice, heldSelection?.role);
    const name = referenceName || subject.name;
    const inspection = { ...previous, origin: preview.origin_id, checkpoint: preview.checkpoint_id,
      family: previous?.family ?? subject.family, id: previous?.id ?? subject.id,
      name: previous?.name ?? (name || subject.id), loading: !previous?.sides, previewId: preview.preview_id,
      lineage: this.previewLineage, published: false, choiceId, heldSelection,
      focusSide: focusSide ?? previous?.focusSide };
    const read = this.readHeldChoice(preview, choiceId);
    await this.readPreviewInspection(preview, inspection, intent, async () => {
      const status = await read.dispatched;
      return { status, read: () => read.request };
    }, {...subject, name, kind: choice.kind, fields: choice.fields});
  }

  private async readPreviewUnit(
    preview: SharingPreview, family: string, id: string, name: string | undefined, published: boolean,
    intent: InspectionIntent, focusSide?: string,
  ): Promise<void> {
    const inspection = { origin: preview.origin_id, checkpoint: preview.checkpoint_id, family, id,
      name: name || id, loading: true, previewId: preview.preview_id, lineage: this.previewLineage, published, focusSide };
    await this.readPreviewInspection(preview, inspection, intent, async () => {
      const client = await this.deps.clientProvider();
      if (!client) throw new Error(T.engineDown);
      return { status: "sent", read: () =>
        client.sharingPreviewUnit(preview.origin_id, preview.operation, preview.preview_id, family, id, published) };
    });
  }

  /** Acquisition can outlive a click, a refresh, or the webview that sent it. */
  private async readPreviewInspection(
    preview: SharingPreview, inspection: NonNullable<SharingPanel["inspection"]>, intent: InspectionIntent | undefined,
    acquire: () => Promise<{status: Dispatch; read: () => Promise<SharingPreviewChoiceResponse | undefined>}>,
    choiceRecord?: SharingChoice["unit"] & Pick<SharingChoice, "kind" | "fields">,
  ): Promise<void> {
    const sourceGeneration = this.inspecting;
    const lineage = inspection.lineage!;
    const refresh = intent ? undefined : { generation: sourceGeneration, preview };
    if (refresh) this.refreshPending = refresh;
    let cancelled = false;
    try {
      let dispatch;
      try {
        dispatch = await acquire();
        if (typeof dispatch.status === "object") throw dispatch.status.failed;
      } catch (error) {
        if (intent) {
          if (this.ownsIntent(intent) && intent.order === this.openIntents && intent.reviewRevision === this.reviewRevision
              && this.preview === preview && this.previewLineage === lineage) {
            this.say("preview", { errors: [T.engineDown] });
            this.postState();
          }
        } else if (this.interactive(preview, lineage, sourceGeneration)) {
          this.inspection = { ...inspection, loading: false, earlier: !!inspection.sides, error: errorText(error), waiting: false };
          this.postInspection();
        }
        return;
      }
      if (dispatch.status === "cancelled" || !this.interactive(preview, lineage, intent ? intent.generation : sourceGeneration)) {
        cancelled = true;
        return;
      }
      if (intent && !this.assignIntent(intent)) return;
      const generation = intent ? ++this.inspecting : sourceGeneration;
      const token = Symbol();
      this.inspection = { ...inspection, pendingRead: token };
      if (intent) {
        this.contents = null;
        this.browsing = null;
        this.deps.rememberInspection?.(undefined);
        this.openInspection();
      }
      const current = () => this.inspecting === generation && this.preview === preview &&
        this.previewLineage === lineage && this.inspection?.pendingRead === token;
      try {
        const result = await dispatch.read();
        if (!current() || !result) return;
        const sideNames = Object.fromEntries(result.sides.map(row => [row.side, this.sideText(row.side)]));
        const sideCheckpoints = Object.fromEntries(result.sides.flatMap(row => {
          const id = preview.sides?.find(side => side.side === row.side)?.checkpoint_id ?? /:([a-f0-9]{64})$/.exec(row.side)?.[1];
          return id ? [[row.side, id]] : [];
        }));
        const selection = inspection.heldSelection;
        const row = selection && result.sides.find(side =>
          side.side === selection.side && side.role === selection.role && side.content != null);
        // An absent exact version retains the heading from its last populated read.
        const identity = selection ? row : choiceRecord;
        this.inspection = { ...inspection, loading: false, waiting: false, earlier: false, error: undefined,
          ...(identity ? {family: identity.family, id: identity.id, name: choiceRecord?.name || identity.id} : {}),
          ...(selection && row ? {heldSelection: {...selection, sideName: sideNames[row.side]}} : {}),
          pendingRead: undefined, sides: result.sides, sideNames, sideCheckpoints, sidesPreviewId: preview.preview_id,
          kind: choiceRecord?.kind, fields: choiceRecord?.fields };
      } catch (error) {
        if (!current()) return;
        this.inspection = { ...inspection, loading: false, waiting: false, pendingRead: undefined,
          error: errorText(error), earlier: !!inspection.sides };
      }
      this.postInspection();
    } finally {
      if (refresh && this.refreshPending === refresh) {
        this.refreshPending = undefined;
        if (cancelled && this.interactive(preview, lineage, sourceGeneration)) queueMicrotask(() => this.postState());
      }
    }
  }

  private directoryMembers(content: unknown): NonNullable<SharingInspectionView["members"]> {
    const payload = content as { members?: SharingInspectionView["members"]; entries?: Array<[string, string]> } | null;
    if (Array.isArray(payload?.members)) return payload.members;
    return Array.isArray(payload?.entries)
      ? payload.entries.map(([path, object]) => ({ path, object })) : [];
  }

  /** Inspect the same native side and identity shown in a comparison column. */
  private async inspectNative(
    side: string, family: string, id: string, name?: string, member?: string, intent = this.newIntent(),
  ): Promise<void> {
    const origin = this.selected;
    if (!origin || !family || !id) return;
    const checkpoint = side === "workspace" ? side : side.startsWith(origin + ":") ? side.slice(origin.length + 1) : "";
    if (side !== "workspace" && !/^[a-f0-9]{64}$/.test(checkpoint)) return;
    const inspection = { origin, checkpoint, family, id, name: name || id, member, nativeSide: side, loading: true };
    if (!this.assignIntent(intent)) return;
    const generation = ++this.inspecting;
    this.inspection = inspection;
    this.contents = null;
    this.browsing = null;
    this.deps.rememberInspection?.({
      kind: "unit", originId: origin, checkpoint, family, id, name: inspection.name, member, nativeSide: side,
    });
    this.openInspection();
    try {
      const client = await this.deps.clientProvider();
      if (generation !== this.inspecting) return;
      if (!client) throw new Error(T.engineDown);
      const unit = await this.readSide(client, side, family, id, member);
      if (this.inspecting !== generation) return;
      const content = unit.content as { label?: unknown; title?: unknown } | null;
      const label = content?.label ?? content?.title;
      this.inspection = { ...inspection, name: name || (typeof label === "string" && label ? label : id), loading: false,
        ...(side === "workspace" ? { workspace: unit } : { incoming: unit as SharingUnitResponse }) };
    } catch (error) {
      if (this.inspecting !== generation) return;
      this.inspection = { ...inspection, loading: false, error: errorText(error) };
    }
    if (generation === this.inspecting) this.postInspection();
  }

  private async browse(checkpoint: string, origin: string | null = this.selected, intent = this.newIntent()): Promise<void> {
    const originId = origin;
    if (!originId || !checkpoint) { return; }
    if (!this.assignIntent(intent)) return;
    const generation = ++this.inspecting;
    this.inspection = null;
    this.contents = null;
    this.browsing = { origin: originId, checkpoint, loading: true };
    this.deps.rememberInspection?.({ kind: "contents", originId, checkpoint });
    this.openInspection();
    try {
      const client = await this.deps.clientProvider();
      if (generation !== this.inspecting) return;
      if (!client) { throw new Error(T.engineDown); }
      const contents = await client.sharingContents(originId, checkpoint);
      if (this.inspecting === generation) {
        this.contents = contents;
        this.browsing = null;
      }
    } catch (error) {
      if (this.inspecting === generation) {
        this.browsing = { origin: originId, checkpoint, loading: false, error: errorText(error) };
      }
    }
    if (generation === this.inspecting) this.postInspection();
  }

  /** Inspect a unit of `origin`'s checkpoint beside the workspace's, or one
   *  member of its directory, and record it as what the inspection is about. */
  private async inspectUnit(
    origin: string | null, checkpoint: string, family: string, id: string, member?: string,
    absentIncoming = false, name?: string, intent = this.newIntent()
  ): Promise<void> {
    const originId = origin;
    if (!originId || !checkpoint || !family || !id) { return; }
    if (!this.assignIntent(intent)) return;
    const generation = ++this.inspecting;
    if (this.contents?.checkpoint_id !== checkpoint || this.contents.origin_id !== originId) this.contents = null;
    const listed = this.contents?.units.find((row) => row.family === family && row.id === id);
    const inspection = { origin: originId, checkpoint, family, id, member, absentIncoming, loading: true,
      name: name || listed?.name || id };
    this.inspection = inspection;
    this.browsing = null;
    this.deps.rememberInspection?.({
      kind: "unit", originId, checkpoint, family, id, name: inspection.name,
      ...(member !== undefined ? { member } : {}), ...(absentIncoming ? { absentIncoming } : {}),
    });
    this.openInspection();
    let client;
    try {
      client = await this.deps.clientProvider();
      if (!client) throw new Error(T.engineDown);
    } catch (error) {
      if (generation === this.inspecting) {
        this.inspection = { ...inspection, loading: false, error: errorText(error) };
        this.postInspection();
      }
      return;
    }
    if (generation !== this.inspecting) return;
    const [incoming, workspace, contents] = await Promise.allSettled([
      absentIncoming ? Promise.resolve(undefined) : client.sharingUnit(originId, checkpoint, family, id, member),
      member === undefined ? client.sharingWorkspaceUnit(family, id) : Promise.resolve(undefined),
      this.contents ? Promise.resolve(this.contents) : client.sharingContents(originId, checkpoint),
    ]);
    if (this.inspecting !== generation) { return; }
    const paired = pairedPaperFamily(family, id);
    const listing = contents.status === "fulfilled" ? contents.value : undefined;
    const absent = member === undefined && incoming.status === "rejected" && !!listing &&
      !listing.units.some((row) => (row.family === family || row.family === paired) && row.id === id);
    this.inspection = { ...inspection, loading: false, ...(absent ? { absentIncoming: true } : {}),
      ...(absent ? {} : incoming.status === "fulfilled" ? { incoming: incoming.value } : { error: errorText(incoming.reason) }),
      ...(workspace.status === "fulfilled" ? { workspace: workspace.value } : { workspaceError: errorText(workspace.reason) }),
    };
    if (contents.status === "fulfilled") { this.contents = contents.value; }
    if (generation === this.inspecting) this.postInspection();
  }

  /** A choice's comparison follows the preview shown: once a resolution
   *  answers, a choice still offered is read again in place from the preview
   *  it answered with, and one no longer offered, or a preview applied,
   *  discarded or set aside, retires the comparison. */
  private followInspection(): void {
    const reading = this.inspection;
    if (!reading?.previewId || reading.retired) return;
    const preview = this.preview;
    const changed = reading.previewId !== preview?.preview_id;
    if (!preview || reading.lineage !== this.previewLineage || (!reading.choiceId && changed)) {
      this.retireInspection();
      return;
    }
    if (changed && (!reading.waiting || reading.pendingRead)) {
      reading.pendingRead = undefined;
      reading.waiting = true;
      reading.loading = false;
      reading.error = undefined;
      if (!reading.sides?.length) this.postInspection();
    }
    this.updateInspectionControls();
    if (!reading.choiceId || this.previewDirty || this.resolvingAnswers) return;
    if (!preview.choices.some(choice => choice.choice_id === reading.choiceId)) {
      this.retireInspection();
    } else if (changed && this.interactive(preview, reading.lineage) &&
        !(this.refreshPending?.preview === preview && this.refreshPending.generation === this.inspecting)) {
      void this.readChoice(preview, reading.choiceId);
    }
  }

  private updateInspectionControls(): void {
    const reading = this.inspection;
    if (!reading?.sidesPreviewId) return;
    this.inspector.controls(this.inspecting, reading.sidesPreviewId, this.heldLinksEnabled(), !!reading.waiting);
  }

  private heldLinksEnabled(): boolean {
    const reading = this.inspection;
    return !!this.preview && !!reading && !reading.retired && !reading.waiting && !reading.earlier
      && reading.sidesPreviewId === this.preview.preview_id && this.interactive(this.preview, reading.lineage!);
  }

  private retireInspection(): void {
    const reading = this.inspection;
    if (!reading?.previewId || reading.retired) return;
    this.inspection = { ...reading, retired: reading.choiceId ? "choice" : "unit", pendingRead: undefined, loading: false };
    this.inspecting++;
    this.postInspection();
  }

  /** Show the inspection beside the panel, a new one taking the focus. */
  private openInspection(): void {
    this.inspectionsOpened += 1;
    this.postInspection(true);
  }

  /** Keep a held inspection's displayed heading with its read, including the side it was narrowed to. */
  private postInspection(reveal = false): void {
    const view = this.inspectionView();
    if (!view) return;
    if (this.inspection?.previewId && !view.retired) {
      const {name, family, detail, checkpoint, checkpointId} = view;
      this.inspection.displayedHeading = {name, family, detail, checkpoint, checkpointId};
    }
    if (reveal) this.inspector.show(view);
    else this.inspector.update(view);
  }

  /** The side a preview, a Diff or an inspection names, as the panel names it:
   *  its collaborator and its checkpoint. */
  private sideText(side: string): string {
    if (side === "result") return T.previewResult;
    if (side === "workspace") {
      return side;
    }
    const named = this.preview?.sides?.find((entry) => entry.side === side);
    const checkpointId = named?.checkpoint_id ?? side.split(":").pop() ?? side;
    const row = this.checkpoints.find((item) => item.checkpoint_id === checkpointId);
    const collaborator = named?.collaborator_name ?? row?.collaborator_name;
    const checkpoint = checkpointName(checkpointId, row?.note?.label);
    return collaborator ? fillText(T.sideName, { collaborator, checkpoint }) : checkpoint;
  }

  /** The inspection as its view shows it: the unit by name, its identity as
   *  detail, each version it read, and their comparison where two or more are
   *  present. */
  private inspectionView(): SharingInspectionView | null {
    const reading = this.inspection;
    const contents = this.contents;
    const checkpoint = reading?.checkpoint ?? contents?.checkpoint_id ?? this.browsing?.checkpoint;
    if (!checkpoint) {
      return null;
    }
    const contentsView = contents ? {
      checkpoint: contents.checkpoint_id,
      ...(contents.database_modified ? { databaseWarning: contents.database_warning || T.databaseModified } : {}),
      rows: contents.units.map((row) => ({
        family: row.family, id: row.id, name: row.name, checkpoint: contents.checkpoint_id,
      })),
    } : undefined;
    const base = {
      generation: this.inspecting, interactive: this.heldLinksEnabled(),
      opened: this.inspectionsOpened,
      checkpoint: checkpoint === "workspace" ? T.currentWorkspace : this.checkpointText(checkpoint),
      checkpointId: checkpoint,
      ...(contentsView ? { contents: contentsView } : {}),
    };
    if (!reading) {
      return {
        ...base, name: fillText(T.inspectionTitle, { checkpoint: this.checkpointText(checkpoint), detail: T.contents }),
        family: "", detail: checkpoint, loading: !!this.browsing?.loading, columns: [],
        ...(this.browsing?.error ? { error: this.browsing.error } : {}),
      };
    }
    const family = reading.incoming?.family ?? reading.family;
    const selection = reading.heldSelection;
    const view: SharingInspectionView = {
      ...base, name: reading.name, family, detail: reading.member ? `${reading.id} · ${reading.member}` : reading.id,
      loading: reading.loading, columns: [],
      ...(selection ? {checkpoint: selection.side === "workspace" ? T.reviewHeldWorkspace : selection.sideName} : {}),
      ...(reading.retired ? { ...reading.displayedHeading, retired: reading.retired } : {}),
      ...(reading.previewId ? { browseAvailable: false } : {}),
      ...(reading.sidesPreviewId ? { preview: { id: reading.sidesPreviewId, published: reading.published === true } } : {}),
    };
    if (reading.loading || reading.retired) {
      return view;
    }
    if (reading.previewId) {
      const sides = reading.sides ?? [];
      const split = reading.choiceId
        ? reviewVersions({kind: reading.focusSide ? undefined : reading.kind}, sides)
        : { versions: sides, related: [] };
      let versions = split.versions;
      if (selection) versions = sides.filter(row => row.side === selection.side && row.role === selection.role);
      const present = versions.filter(row => row.content != null);
      const focused = reading.focusSide && present.find(row => row.side === reading.focusSide);
      const narrowed = !!reading.focusSide || !reading.choiceId || !!selection;
      const shown = focused ? [focused] : present.length && (narrowed || present.length >= 2) ? present : versions;
      const sideName = (side: string) => selection?.side === side ? selection.sideName : reading.sideNames?.[side] ?? side;
      const label = (side: string) => side === "workspace" ? T.reviewHeldWorkspace : sideName(side);
      const columnTitle = (side: string, role: string) => [sideName(side), role].filter(Boolean).join(" · ");
      const column = (row: typeof sides[number]): SharingInspectionColumn => ({
        title: columnTitle(row.side, row.role),
        ...(row.content == null ? { absent: T.absentSide } : {
          content: row.shape === "directory" ? directoryFields(row.content) : row.content,
          references: row.references ?? [],
        }),
        ...(row.shape === "file" && row.content != null && !("size" in (row.content as object)) ? {note: T.contentUnavailable} : {}),
      });
      view.columns = shown.map(column);
      if (selection && !shown.length && reading.sidesPreviewId) {
        view.columns = [{title: columnTitle(selection.side, selection.role), absent: T.absentSide}];
      }
      if (narrowed) {
        const row = shown.length === 1 && shown[0].content != null ? shown[0] : undefined;
        if (!selection) {
          view.checkpoint = row ? label(row.side) : "";
          view.detail = row?.id ?? view.detail;
          view.family = row?.family ?? view.family;
        }
        const checkpointId = row && reading.sideCheckpoints?.[row.side];
        if (checkpointId) {
          view.checkpointId = checkpointId;
          view.browseAvailable = true;
        }
      } else {
        view.browseAvailable = present.some(row => reading.sideCheckpoints?.[row.side] === reading.checkpoint);
      }
      if (reading.waiting) view.note = T.reviewEvidenceWaiting;
      else if (reading.earlier) view.note = T.earlierComparison;
      else if (sides.length) view.note = reading.published || (focused ? focused.side === "result" : present.length === 1 && present[0].side === "result")
        ? T.previewHeldContents : T.previewContents;
      if (shown.length >= 2 && present.length >= 2) {
        view.comparison = compareHeldRecords(view.columns.map(item => item.content), reading.fields);
      }
      if (!selection && split.related.length) view.others = split.related.map(column);
      if (reading.error) view.error = reading.error;
      return view;
    }
    if (reading.nativeSide) {
      const unit = reading.workspace ?? reading.incoming;
      view.browseAvailable = reading.nativeSide !== "workspace";
      view.columns = [{
        title: reading.nativeSide === "workspace" ? T.currentWorkspace : this.sideText(reading.nativeSide),
        content: unit?.content, references: unit?.references,
        ...(unit?.database_modified ? { databaseWarning: unit.database_warning || T.databaseModified } : {}),
        ...(reading.error ? { error: reading.error } : {}),
      }];
      if (unit?.shape === "directory" && !reading.member) view.members = this.directoryMembers(unit.content);
      return view;
    }
    const incoming: SharingInspectionColumn = {
      title: this.sideText(`${reading.origin}:${reading.checkpoint}`),
      ...(reading.absentIncoming ? { absent: T.absentCheckpoint }
        : reading.error ? { error: reading.error }
          : { content: reading.incoming?.content, references: reading.incoming?.references ?? [] }),
      ...(reading.incoming?.database_modified ? { databaseWarning: reading.incoming.database_warning || T.databaseModified } : {}),
    };
    view.columns = [incoming];
    if (!reading.member) {
      view.columns.push({
        title: T.currentWorkspace,
        ...(reading.workspaceError ? { absent: reading.workspaceError }
          : { content: reading.workspace?.content, references: reading.workspace?.references ?? [] }),
      });
    }
    const present = view.columns.filter((column) => column.content != null);
    if (present.length >= 2) {
      view.comparison = compareRecords(present.map((column) => column.content));
      view.columns = present;
    }
    const members = (reading.incoming?.content as { members?: Array<{ path: string; size: number; object?: string }> } | undefined)?.members;
    if (Array.isArray(members)) { view.members = members; }
    const related = (contents?.units ?? []).filter((row) => (row.related ?? []).some(ref => ref.family === family && ref.id === reading.id));
    if (related.length) {
      view.related = related.map((row) => ({ family: row.family, id: row.id, name: row.name, checkpoint }));
    }
    return view;
  }

  private async restore(checkpoint: string): Promise<void> {
    const origin = this.selectedOrigin();
    if (!origin?.folder || origin.audience !== "personal" || this.busy || this.resolvingAnswers) { return; }
    const confirm = await vscode.window.showWarningMessage(
      fillText(T.restoreConfirm, { checkpoint: this.checkpointText(checkpoint) }),
      { modal: true }, T.restoreWorkspace
    );
    if (confirm !== T.restoreWorkspace || this.selected !== origin.origin_id || !this.begin("restore", "checkpoints", checkpoint)) { return; }
    try {
      const client = await this.clientOrRefuse();
      if (client) {
        const send = (loadModified: boolean) => this.tracked(client, origin.origin_id, requestId =>
          client.restoreSharingWorkspace(origin.folder!, checkpoint, requestId, loadModified));
        let result = await send(false);
        if (!result.ok && result.database_modified) {
          const consent = await vscode.window.showWarningMessage(messages(result.errors).join("\n\n"), { modal: true }, T.loadModified);
          if (consent === T.loadModified) { result = await send(true); }
        }
        if (result.ok) {
          const named = this.checkpointText(checkpoint);
          this.switchOrigin(result.origin.origin_id);
          await this.reload();
          this.say("checkpoints", {
            row: checkpoint,
            notice: fillText(result.restored.length ? T.restoredWithOthers : T.restored, { checkpoint: named }),
            warnings: messages(result.warnings),
          });
        } else { this.refuse(messages(result.errors)); }
      }
    } catch (error) { this.refuse([errorText(error)]); }
    await this.finish();
  }

  private async retryPush(attemptId: string): Promise<void> {
    const originId = this.selected;
    if (!originId || !(this.pushAttempt?.attempt_id === attemptId || this.attempts.some(attempt => attempt.attempt_id === attemptId)) || !this.begin("push", "push")) { return; }
    try {
      const client = await this.clientOrRefuse();
      if (client) {
        const result = await this.tracked(client, originId, requestId => client.confirmSharingPush(originId, attemptId, requestId));
        if (result.ok) {
          this.kept.delete(originId);
          this.pushesLanded += 1;
          this.lastPushedOrigin = originId;
          if (this.selected === originId) {
            this.pushed = result; this.pushPreview = null; this.pushAttempt = null;
            this.draft = result.draft;
            // The history lists the checkpoint first, so the outcome names it
            // by the label its note carries.
            await this.loadCheckpoints();
            this.say("push", {
              notice: fillText(T.pushedTitle, { checkpoint: this.checkpointText(result.checkpoint_id) }),
              stamp: draftStamp(result.draft),
            });
          }
        } else { this.refuse(messages(result.errors)); }
      }
    } catch (error) { this.refuse([errorText(error)]); }
    await this.loadAttempts();
    await this.finish();
  }

  // ---- webview -------------------------------------------------------------

  protected renderHtml(webview: vscode.Webview): string {
    const scriptNonce = nonce();
    const assets = smartFieldKatexAssets(this.deps.context, webview);
    const sharingAsset = (file: string) => webviewDistUri(this.deps.context, webview, "webview/" + file).toString();
    const text = (key: keyof typeof T): string => escapeHtml(T[key] as string);
    const textJson = JSON.stringify(T).replace(/</g, "\\u003c");
    return /* html */ `
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${scriptNonce}'; style-src 'unsafe-inline' ${webview.cspSource}; font-src ${webview.cspSource} data:;" />
  <link rel="stylesheet" href="${assets.cssHref}">
  <style>
    ${smartFieldStyles()}
    ${baseStyles()}
    ${tokensCss()}
    ${listRowStyles()}
    ${keyedListStyles()}
    .zone { border: 1px solid var(--vscode-panel-border, rgba(127,127,127,0.25)); border-radius: 6px; padding: 10px 12px; margin: 0 0 12px; }
    .zone-title { font-weight: 700; font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; color: var(--vscode-descriptionForeground); margin-bottom: 6px; }
    .zone-actions { margin-top: 8px; display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
    .toolbar .spacer { flex: 1; }
    .notice { color: var(--vscode-descriptionForeground); font-size: 12px; margin: 0 0 8px; }
    .error-line { color: var(--vscode-errorForeground); font-size: 12px; margin: 0 0 8px; }
    .error-line div + div { margin-top: 2px; }
    .empty-note { color: var(--vscode-descriptionForeground); font-size: 12px; padding: 4px 0; }
    .warnings { border-left: 3px solid var(--vscode-editorWarning-foreground); padding: 4px 8px; margin: 0 0 8px; font-size: 12px; }
    .warnings ul { margin: 4px 0 0; padding-left: 18px; }
    .sh-outcome { margin: 8px 0 0; }
    .sh-outcome .notice, .sh-outcome .error-line, .sh-outcome .warnings { margin: 4px 0; }
    .sh-agents { font-size: 12px; margin: 8px 0 0; }
    .sh-list .op-row { grid-template-columns: 1fr; }
    .sh-list button.op-row-title { text-align: left; }
    .zone-actions label, .zone-actions input { font-size: 12px; }
    .sh-line, .op-row-meta { overflow-wrap: anywhere; }
    #persistentAttempts { margin-top: 10px; }

    .sh-list .op-row.sh-selected { background: var(--vscode-list-inactiveSelectionBackground); }
    .sh-list .op-row.sh-highlight { box-shadow: inset 3px 0 0 var(--vscode-focusBorder); }
    .sh-line { font-size: 12px; margin: 3px 0; overflow-wrap: anywhere; }
    .sh-line .muted { margin-right: 4px; }
    .sh-sub { font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; color: var(--vscode-descriptionForeground); margin: 10px 0 4px; }
    .sh-arrival { flex: none; font-size: 10px; text-transform: uppercase; letter-spacing: 0.04em; border: 1px solid currentColor; border-radius: 999px; padding: 0 6px; }
    .sh-arrival-complete { color: var(--vscode-testing-iconPassed, #73c991); }
    .sh-arrival-arriving { color: var(--vscode-descriptionForeground); }
    .sh-arrival-invalid { color: var(--vscode-errorForeground, #f48771); }
    .sh-arrival-unsupported { color: var(--vscode-editorWarning-foreground); }
    .sh-modified { color: var(--vscode-editorWarning-foreground); }
    .sh-actions { flex: none; display: flex; gap: 8px; flex-wrap: wrap; max-width: 100%; }
    @media (max-width: 680px) {
      .sh-list .op-row-head { flex-wrap: wrap; }
      .sh-list .op-row-title { min-width: 100px; }
      .sh-actions { flex-basis: 100%; }
      .sh-list .op-row-meta { white-space: normal; }
    }
    button.sh-name { font-weight: 700; }
    .sh-plan { font-size: 12px; }
    .sh-plan ul { margin: 2px 0 0; padding-left: 18px; }
    .sh-plan li { overflow-wrap: anywhere; }
    details.sh-plan summary, details.sh-summary > summary { cursor: pointer; }
    details.sh-summary { margin-top: 10px; }
    .sh-diff-family { font-size: 12px; margin: 6px 0; }
    .sh-diff-family ul { margin: 2px 0 0; padding-left: 18px; }
    .sh-note { font-size: 12px; margin: 3px 0; overflow-wrap: anywhere; }
    .sh-note [data-note="message"] { white-space: pre-wrap; }
    .sh-note .muted { margin-left: 6px; font-style: italic; }
    .sh-note-editor { display: flex; flex-direction: column; gap: 6px; margin-top: 6px; font-size: 12px; }
    .sh-note-editor input, .sh-note-editor textarea, .zone-actions textarea { font-size: 12px; width: 100%; box-sizing: border-box; }
    #pushZone, #noteZone { border: 0; border-top: 1px solid var(--vscode-panel-border); border-radius: 0; padding: 12px 0; margin: 0; }
    #pushZone { padding: 12px 22px 14px; background: var(--vscode-editorWidget-background, var(--vscode-editor-background)); }
    #pushForm, #pushPreview { max-width:716px; }
    #pushZone .sh-publish-heading { display:flex; align-items:baseline; justify-content:space-between; gap:12px; }
    #pushZone .sh-publish-heading .zone-title { margin:0; }
    #pushZone .sh-publisher { font-size:12px; color:var(--vscode-descriptionForeground); }
    #pushZone .sh-publisher summary { cursor:pointer; }
    #pushZone .sh-publisher input { display:block; margin-top:5px; max-width:100%; box-sizing:border-box; }
    #pushZone .sh-note-editor { gap:8px; margin-top:10px; }
    #pushZone .sh-note-editor input { display:block; }
    #pushZone .sh-publish-label { position:absolute; width:1px; height:1px; padding:0; margin:-1px; overflow:hidden; clip:rect(0,0,0,0); white-space:nowrap; border:0; }
    #pushMessageHost .op-sf-view { min-height:42px; background:var(--vscode-input-background); }
    #pushZone .sh-publish-hint { margin:12px 0 0; color:var(--vscode-descriptionForeground); font-size:12px; }
    #pushPreview:not([hidden]) { margin-top:10px; padding:14px; border:1px solid var(--vscode-focusBorder); border-radius:5px; background:var(--sh-home-accent); }
    #pushSheetHeading { display:flex; gap:10px; align-items:center; font-size:14px; font-weight:600; }
    #pushPreview .sh-line { display:grid; grid-template-columns:96px minmax(0, 1fr); gap:10px; margin:5px 0; }
    #pushPreview .sh-line .muted { margin:0; }
    #pushPreview [data-push-note="message"] { white-space:pre-wrap; }
    #pushPreview .zone-actions { margin-top:12px; }
    #pushPreview:not([hidden]) { box-sizing:border-box; max-height:50vh; overflow:auto; }
    #pushZone .op-sf-status, #noteZone .op-sf-status { display:none; }
    code { font-family: var(--vscode-editor-font-family, monospace); }
  </style>
  <link rel="stylesheet" href="${sharingAsset("sharing.css")}">
</head>
<body>
  <div class="toolbar sharing-toolbar">
    <details class="sharing-origin-menu" id="originMenu" name="sharing-toolbar">
      <summary>
        <span id="originSymbol">${sharingIcon("folder")}</span><span id="originMenuTitle">Choose a share folder</span>${sharingIcon("chevron")}
      </summary>
      <div class="zone" id="originsZone">
        <div class="zone-title">${text("originsHeading")}</div>
        <div id="originsEmpty" class="empty-note" hidden>${text("noOrigins")} Choose Add share folder to attach an existing folder or create a new origin.</div>
        <div id="origins" class="op-list sh-list"></div>
        <button id="btnAddShareFolder" class="secondary">${text("addShareFolder")}</button>
        <span class="muted" data-zone-progress="origins" hidden></span>
      </div>
    </details>
    <span class="sharing-origin-status" id="originStatus"><span id="originAudience"></span><span id="originAvailability" hidden></span></span>
    <span class="spacer"></span>
    <span id="busyLine" class="muted" hidden>${text("working")}</span>
    <details class="sharing-name-menu" id="nameMenu" name="sharing-toolbar" hidden>
      <summary id="nameMenuTitle">Set your name…</summary>
      <div class="sharing-name-popup">
        <label for="toolbarNameInput">Your name in this folder</label>
        <input id="toolbarNameInput" type="text" />
        <div class="zone-actions"><button id="saveToolbarName">Save name</button><button id="cancelToolbarName" class="secondary">Cancel</button></div>
      </div>
    </details>
    <details class="sharing-more-menu" id="moreMenu" name="sharing-toolbar">
      <summary aria-label="More sharing actions" title="More sharing actions">${sharingIcon("more")}</summary>
      <div class="sharing-menu-popup">
        <button id="btnRefresh">${sharingIcon("sync")}Check the folder now</button>
        <button id="moreName" hidden>${sharingIcon("person")}Change your name…</button>
        <button id="moreLocate" hidden>${sharingIcon("folder")}Locate folder…</button>
        <button id="moreDetach" hidden>${sharingIcon("close")}Detach this folder…</button>
      </div>
    </details>
  </div>
  <div class="panel">
    <div id="errorLine" class="error-line" hidden></div>
    <div id="noticeLine" class="notice" hidden></div>
    <div id="originsError" class="error-line" hidden></div>
    <div class="sh-outcome" data-outcome="origins" role="status" aria-live="polite" hidden></div>
    <div id="warnings" class="warnings" hidden>
      <strong>${text("warningsHeading")}</strong>
      <ul id="warningList"></ul>
    </div>

    <section id="sharingFirstRun" class="zone" hidden>
      <h2>Share this research</h2>
      <p>Use a folder to exchange checkpoints. Open an existing share folder or create one in an empty folder.</p>
      <div class="sharing-steps">
        <div>${operationGlyph("push")}<h3>Push</h3>Create a permanent checkpoint.</div>
        <div>${operationGlyph("pull")}<h3>Pull</h3>Add another checkpoint’s work.</div>
        <div>${operationGlyph("move")}<h3>Move Base</h3>Change the checkpoint your workspace builds on.</div>
      </div>
      <button id="firstRunAdd">${sharingIcon("folder")}Choose a folder…</button>
    </section>

    <main id="sharingHome" hidden></main>
    <section class="sh-home-draft" id="draftZone" aria-labelledby="draftHeading" hidden>
      <h3 class="sh-sub" id="draftHeading">${text("draftHeading")}</h3>
      <div id="draftError" class="error-line" role="status" hidden></div>
      <div id="draft"></div>
      <h4 class="sh-sub" id="pendingHeading" hidden>${text("pendingHeading")}</h4>
      <p id="pendingEmpty" class="sh-home-muted" hidden>${text("noPending")}</p>
      <div id="pendingSources" class="op-list sh-home-draft-sources"></div>
      <section class="sh-home-draft-scope" id="scope" aria-labelledby="draftScopeHeading" hidden>
        <h3 class="sh-sub" id="draftScopeHeading">${text("draftScopeHeading")}</h3>
        <p class="sh-home-muted" id="scopeResearch"></p>
        <div id="scopeChoices" role="group" aria-label="${text("draftScopeExtras")}" hidden></div>
      </section>
      <span class="muted" data-zone-progress="draft" hidden></span>
      <div class="sh-outcome" data-outcome="draft" role="status" aria-live="polite" hidden></div>
    </section>

    <div class="zone" id="pushZone" hidden>
      <div class="sh-publish-heading">
        <div class="zone-title">Push</div>
        <details class="sh-publisher"><summary id="pushPublisher">Set your name</summary>
          <label>${text("collaboratorName")} <input id="collaboratorName" type="text" required /></label>
        </details>
      </div>
      <div id="pushForm">
        <div class="sh-note-editor">
          <label><span class="sh-publish-label">${text("noteLabel")}</span><input id="pushLabel" type="text" placeholder="Checkpoint title" /></label>
          <div><span class="sh-publish-label">${text("noteMessage")}</span><div id="pushMessageHost"></div></div>
        </div>
        <p class="sh-publish-hint">Review the captured scope and contents before pushing.</p>
        <div class="zone-actions">
          <button id="preparePush">${text("preparePush")}</button>
        </div>
      </div>
      <span class="muted" data-zone-progress="push" hidden></span>
      <div id="pushPreview" hidden></div>
      <div id="pushAttempt" class="error-line" hidden></div>
      <div class="sh-outcome" data-outcome="push" role="status" aria-live="polite" hidden></div>
      <div id="pushResult" hidden></div>
      <div id="persistentAttempts" aria-live="polite"></div>
    </div>

    <div class="zone" id="noteZone" hidden>
      <div class="zone-title" id="noteTitle"></div>
      <div class="zone-actions">
        <label>${text("collaboratorName")} <input id="noteName" type="text" /></label>
      </div>
      <div class="sh-note-editor">
        <label>${text("noteLabel")} <input id="noteLabel" type="text" /></label>
        <div>${text("noteMessage")} <div id="noteMessageHost"></div></div>
      </div>
      <div class="zone-actions">
        <button id="saveNote">${text("saveNote")}</button>
        <button id="cancelNote" class="secondary">${text("cancelNote")}</button>
        <span class="muted" data-zone-progress="note" hidden></span>
      </div>
      <div class="sh-outcome" data-outcome="note" role="status" aria-live="polite" hidden></div>
    </div>

    <div class="zone" id="previewZone" hidden tabindex="-1" aria-label="Sharing preview">
      <div class="zone-title">${text("previewHeading")}</div>
      <div id="coveredAnswer" hidden>
        <div id="coveredTitle" class="sh-line"></div>
        <div class="sh-line">${text("covered")}</div>
        <div class="zone-actions">
          <button id="revisitCovered">${text("revisit")}</button>
          <span class="muted">${text("revisitHint")}</span>
          <button id="discardCovered" class="secondary">${text("discard")}</button>
        </div>
      </div>
      <div id="heldPreview">
        <header class="sh-review-header">
          <div class="sh-review-heading">
            <button id="reviewBack" class="op-link-action">‹ ${text("reviewBack")}</button>
            <span id="previewOperation" class="sh-review-operation"></span>
            <h2 id="previewTitle"></h2><span id="previewByline" class="muted"></span><span id="previewGlyph" aria-hidden="true"></span>
          </div>
          <div id="previewNotice" class="notice" hidden></div>
          <div id="databaseWarning"></div>
          <div class="sh-review-context"><div id="policyControl" class="zone-actions"></div>
          <div id="agentsWarning"></div></div>
        </header>
        <div class="sh-review-frame">
          <nav class="sh-review-nav" aria-label="${text("reviewChoices")}">
            <div id="choices"></div>
          </nav>
          <div class="sh-review-main">
            <div class="sh-review-scroll" id="reviewScroll">
              <div id="reviewCarried"></div>
              <div id="reviewTitle" class="sh-review-title"></div>
              <div id="reviewEvidence" aria-live="polite"></div>
            </div>
            <div class="sh-review-dock">
              <div>
                <div id="conflicts"></div>
                <div id="reviewDecision"></div>
                <button id="reviewNext" class="secondary" hidden>${text("reviewNext")} →</button>
                <div id="previewUpdating" class="notice" role="status" aria-live="polite" hidden>
                  <span id="previewUpdatingText"></span>
                  <button id="resolveAnswers" class="secondary">${text("updatePreview")}</button>
                </div>
              </div>
              <div id="reviewPlan">
                <div id="reviewPlanChanges" class="sh-review-changes"></div>
                <details id="previewSummary" class="sh-summary">
                  <summary class="sh-sub">${text("reviewSummary")}</summary>
                  <div id="previewBasics"></div>
                  <div id="revisitControl" class="zone-actions" hidden>
                    <button id="revisitPreview" class="secondary">${text("revisit")}</button>
                    <span class="muted">${text("revisitHint")}</span>
                  </div>
                  <div id="previewFacts"></div>
                </details>
              </div>
            </div>
          </div>
        </div>
        <div class="sh-review-footer">
          <span id="reviewReady" role="status" class="muted"></span>
          <span class="muted" data-zone-progress="preview" hidden></span>
          <span class="spacer"></span>
          <button id="discardPreview" class="secondary">${text("discard")}</button>
          <button id="applyPreview">${text("apply")}</button>
        </div>
      </div>
      <div class="sh-outcome" data-outcome="preview" role="status" aria-live="polite" hidden></div>
    </div>

    <section id="diffZone" aria-label="Checkpoint comparison" tabindex="-1" hidden></section>
  </div>
  <script nonce="${scriptNonce}" src="${assets.scriptSrc}"></script>
  <script nonce="${scriptNonce}" src="${smartFieldScriptUri(this.deps.context, webview)}"></script>
  <script nonce="${scriptNonce}" src="${sharingAsset("sharing.js")}"></script>
  <script nonce="${scriptNonce}">${keyedListClientScript()}</script>
  <script nonce="${scriptNonce}">
    const vscode = acquireVsCodeApi();
    const T = ${textJson};
    const SHOWN = ${JSON.stringify(CHECKPOINT_ID_SHOWN)};
    const POLICIES = ${JSON.stringify(TRUST_POLICIES)};
    let last = null;
    let rendered = false;
    let hostName = null;
    let formOrigin = null;
    let toolbarOrigin = null;
    const pushForms = new Map();
    const expandedSources = new Set();
    /** The plan sections the user opened, by their part. */
    const openSections = new Set();
    /** The outcomes already brought into view, by sequence. */
    let outcomesSeen = 0;
    /** Finds the control that opened the inspection again, after any rebuild. */
    let inspectionOpener = null;
    const instance = '${randomUUID()}';
    let nextToken = 0;
    const pendingOpeners = new Map();
    function openFrom(node, message) {
      const serial = ++nextToken;
      const actionToken = instance + '/' + serial;
      pendingOpeners.set(actionToken, { serial, find: finder(node) });
      vscode.postMessage({ ...message, actionToken });
    }
    let focusReturnsSeen = null;
    /** The choice answered last and where it stood, so the answer moves it nowhere. */
    let anchor = null;

    const el = (id) => document.getElementById(id);
    // The smart fields save only into this local form. Publishing and note
    // writes still require their explicit Prepare and Save actions.
    window.OPSmartField.init({ postMessage: (frame) => {
      if (frame.type === 'smartfield:save') {
        window.OPSmartField.applyMessage({ type: 'smartfield:saved', fieldId: frame.fieldId, revision: null });
      }
    }});
    const pushMessageField = window.OPSmartField.mount(el('pushMessageHost'), { fieldId:'sharing-push-message', kind:'tex', multiline:true, label:'Push message' });
    const noteMessageField = window.OPSmartField.mount(el('noteMessageHost'), { fieldId:'sharing-note-message', kind:'tex', multiline:true, label:'Checkpoint message' });
    el('pushMessageHost').querySelector('.op-sf-input').id = 'pushMessage';
    el('noteMessageHost').querySelector('.op-sf-input').id = 'noteMessage';
    function setMessage(handle, id, value) { handle.setValue(value); el(id).value = value; }
    let navigationOpener = null;
    let focusedReading = false;
    el('sharingHome').addEventListener('click', event => {
      const button = event.target.closest('[data-home-act]');
      if (button && ['inspect-diff', 'diff', 'diff-base', 'pull', 'revisit', 'move'].includes(button.dataset.homeAct)) {
        const attrs = Object.entries(button.dataset);
        navigationOpener = () => [...el('sharingHome').querySelectorAll('[data-home-act]')].find(node =>
          attrs.every(([key, value]) => node.dataset[key] === value));
      }
    }, true);
    const home = window.OPSharing.createSharingHome(el('sharingHome'), {
      post: message => vscode.postMessage(message),
      select: checkpoint => vscode.postMessage({type: 'select_checkpoint', checkpoint}),
      getState: () => vscode.getState?.(), setState: state => vscode.setState?.(state)
    });
    home.workspaceDraftSlot.append(el('draftZone'));
    home.workspacePublishSlot.append(el('pushZone'));
    home.checkpointSlot.append(el('noteZone'));
    const diffView = window.OPSharing.createSharingDiff(el('diffZone'), message => vscode.postMessage(message));
    ${SHARING_SCRIPT_HELPERS}
    function short(id) { return String(id == null ? '' : id).slice(0, SHOWN); }
    /** A checkpoint of the shown origin: its note's label beside its first
     *  characters, those alone where it has no label. */
    function checkpointText(id) {
      const label = ((last && last.checkpointLabels) || {})[id];
      return label ? fill(T.checkpointNamed, { label: label, id: short(id) }) : short(id);
    }
    function checkpointRef(id) { return '<span class="sh-checkpoint" title="' + esc(id) + '">' + esc(checkpointText(id)) + '</span>'; }
    function line(label, html) {
      return '<div class="sh-line">' + (label ? '<span class="muted">' + esc(label) + '</span>' : '') + html + '</div>';
    }
    function operation(name) { return (T.operations && T.operations[name]) || name; }
    /** Space or Enter on the disclosure toggles its row and restores focus. */
    function keyToggle(list, toggle) {
      el(list).addEventListener('keydown', (ev) => {
        const head = ev.target;
        if (!head.matches || !head.matches('[data-act="expand"]')) { return; }
        if (ev.key !== ' ' && ev.key !== 'Enter') { return; }
        ev.preventDefault();
        const key = head.closest('[data-key]').getAttribute('data-key');
        toggle(key);
        for (const row of el(list).querySelectorAll(':scope > [data-key]:not([data-leaving])')) {
          if (row.getAttribute('data-key') === key) {
            const next = row.querySelector('[data-act="expand"]');
            if (next) { next.focus(); }
          }
        }
      });
    }
    /** A side of a preview or a Diff as shown: the workspace as it is named,
     *  a checkpoint side by its collaborator and its checkpoint. What is sent
     *  back is always the whole label. */
    function sideText(label) {
      if (label === 'result') return T.previewResult;
      const value = String(label == null ? '' : label);
      const match = /:([0-9a-f]{64})$/.exec(value);
      if (!match) { return value; }
      const named = ((last && last.preview && last.preview.sides) || []).find((side) => side.side === value);
      const row = ((last && last.checkpoints) || []).find((item) => item.checkpoint_id === match[1]);
      const collaborator = (named && named.collaborator_name) || (row && row.collaborator_name);
      const checkpoint = checkpointText(match[1]);
      return collaborator ? fill(T.sideName, { collaborator: collaborator, checkpoint: checkpoint }) : checkpoint;
    }
    function sideCode(label) {
      return '<span class="sh-side" title="' + esc(label) + '">' + esc(sideText(label)) + '</span>';
    }
    /** A unit by its display name, its identity as the tooltip. */
    function nameOf(ref) { return (ref && ref.name) || (ref && ref.id) || ''; }
    function plainName(ref) { return '<bdi title="' + esc(ref.id) + '">' + esc(nameOf(ref)) + '</bdi>'; }
    /** A unit the preview names, opening its inspection. */
    function refButton(ref, tooltip = ref.id, keptCopyChoice) {
      return '<button class="op-link-action" data-inspect-ref data-ref-family="' + esc(ref.family) + '" data-ref-id="' + esc(ref.id) +
        '" data-ref-name="' + esc(nameOf(ref)) + '" title="' + esc(tooltip) + '"' +
        (ref.published ? ' data-ref-published' : '') +
        (keptCopyChoice ? ' data-kept-copy-choice="' + esc(keptCopyChoice) + '"' : '') + '>' + bdi(esc(nameOf(ref))) + '</button>';
    }
    /** The unit a plan's map keys, as a reference beside its name. */
    function keyed(preview, key) {
      const at = key.indexOf(':');
      return { family: key.slice(0, at), id: key.slice(at + 1), name: ((preview.plan && preview.plan.names) || {})[key] };
    }

    el('btnAddShareFolder').addEventListener('click', () => vscode.postMessage({ type: 'add_share_folder' }));
    el('firstRunAdd').addEventListener('click', () => vscode.postMessage({ type: 'add_share_folder' }));
    el('nameMenu').addEventListener('toggle', () => {
      if (el('nameMenu').open) {
        el('toolbarNameInput').value = (last && last.collaboratorName) || '';
        el('toolbarNameInput').focus();
      }
    });
    el('saveToolbarName').addEventListener('click', () => {
      if (!last?.selected) return;
      const name = el('toolbarNameInput').value.trim();
      const form = pushForms.get(last.selected);
      if (form) pushForms.set(last.selected, { ...form, name });
      el('collaboratorName').value = name;
      vscode.postMessage({ type:'set_collaborator_name', originId:last.selected, name });
      el('nameMenu').open = false;
    });
    el('cancelToolbarName').addEventListener('click', () => { el('nameMenu').open = false; });
    const menus = document.querySelectorAll('.sharing-toolbar > details');
    function closeMenu(menu) {
      menu.open = false;
      menu.querySelector('summary').focus();
    }
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape') {
        const menu = [...menus].find(item => item.open);
        if (menu) closeMenu(menu);
      }
    });
    document.addEventListener('pointerdown', event => {
      for (const menu of menus) if (!menu.contains(event.target)) menu.open = false;
    });
    el('moreMenu').addEventListener('click', event => {
      const button = event.target.closest('button');
      if (!button) return;
      closeMenu(el('moreMenu'));
      if (button.id === 'btnRefresh') vscode.postMessage({ type: 'refresh' });
      else if (button.id === 'moreName') el('nameMenu').open = true;
      else if (last?.selected) vscode.postMessage({ type: button.id === 'moreLocate' ? 'rebind' : 'detach', originId: last.selected });
    });
    el('preparePush').addEventListener('click', () => {
      const publisher = el('collaboratorName');
      if (!publisher.value.trim()) {
        publisher.closest('details').open = true;
        publisher.value = '';
        publisher.focus();
        publisher.reportValidity();
        return;
      }
      vscode.postMessage({ type: 'push_preview', collaboratorName: publisher.value,
        label: el('pushLabel').value, message: el('pushMessage').value });
    });
    for (const id of ['collaboratorName', 'pushLabel', 'pushMessage']) {
      el(id).addEventListener('input', () => {
        if (id === 'collaboratorName') el('pushPublisher').textContent = el(id).value ? 'as ' + el(id).value : 'Set your name';
        if (formOrigin) pushForms.set(formOrigin, {
          name: el('collaboratorName').value, label: el('pushLabel').value, message: el('pushMessage').value,
        });
        vscode.postMessage({ type: 'push_inputs_changed' });
      });
    }
    el('collaboratorName').addEventListener('change', () => {
      if (formOrigin) vscode.postMessage({ type:'set_collaborator_name', originId:formOrigin, name:el('collaboratorName').value });
    });
    el('pushMessage').addEventListener('keydown', (event) => {
      if (event.key !== 'Escape') return;
      queueMicrotask(() => {
        if (formOrigin) pushForms.set(formOrigin, { name: el('collaboratorName').value, label: el('pushLabel').value, message: el('pushMessage').value });
        vscode.postMessage({ type: 'push_inputs_changed' });
      });
    });
    el('applyPreview').addEventListener('click', () => vscode.postMessage({ type: 'apply' }));
    el('discardPreview').addEventListener('click', () => vscode.postMessage({ type: 'discard_preview' }));
    el('reviewBack').addEventListener('click', () => vscode.postMessage({ type: 'discard_preview' }));
    el('reviewNext').addEventListener('click', () => selectReviewChoice(el('reviewNext').__opNext));
    el('reviewEvidence').addEventListener('click', (ev) => {
      if (ev.target.closest('[data-retry-review]')) { selectReviewChoice(last.reviewChoice?.id, true); }
    });
    el('revisitPreview').addEventListener('click', () => vscode.postMessage({ type: 'revisit' }));
    el('revisitCovered').addEventListener('click', () => vscode.postMessage({ type: 'revisit' }));
    el('discardCovered').addEventListener('click', () => vscode.postMessage({ type: 'discard_preview' }));

    // ---- outcomes: each beside the control that started its action ----
    function outcomeHtml(outcome, shownElsewhere) {
      if (!outcome) { return ''; }
      const errors = (outcome.errors || []).filter((message) => message !== shownElsewhere);
      const warnings = outcome.warnings || [];
      return errors.map((message) => '<div class="error-line" data-outcome-error>' + esc(message) + '</div>').join('') +
        (outcome.notice ? '<div class="notice" data-outcome-notice>' + esc(outcome.notice) + '</div>' : '') +
        (warnings.length ? '<div class="warnings" data-outcome-warnings><strong>' + esc(T.warningsHeading) + '</strong><ul>' +
          warnings.map((message) => '<li>' + esc(message) + '</li>').join('') + '</ul></div>' : '');
    }
    function renderOutcome(zone, shownElsewhere) {
      const host = document.querySelector('[data-outcome="' + zone + '"]');
      const outcome = (last.outcomes || {})[zone];
      const html = outcomeHtml(outcome && outcome.row === undefined ? outcome : null, shownElsewhere);
      host.hidden = !html;
      setHtml(host, html);
    }
    /** The running operation's working line, in the zone it started from. */
    function renderProgress() {
      const running = last.busy ? last.running : null;
      for (const node of document.querySelectorAll('[data-zone-progress]')) {
        const here = !!running && running.row === undefined && node.getAttribute('data-zone-progress') === running.zone;
        node.hidden = !here;
        node.textContent = here ? (last.progressLine || T.working) : '';
      }
    }
    /** A new outcome off screen is brought into view. */
    function revealOutcomes() {
      for (const zone of Object.keys(last.outcomes || {})) {
        const outcome = last.outcomes[zone];
        if (outcome.seq <= outcomesSeen) { continue; }
        outcomesSeen = Math.max(outcomesSeen, outcome.seq);
        const node = outcome.row !== undefined
          ? document.querySelector('#sharingHome [data-home-outcome]')
          : document.querySelector('[data-outcome="' + zone + '"]');
        if (node && !node.hidden && rendered) { node.scrollIntoView?.({ block: 'nearest' }); }
      }
    }

    // ---- inspection: opened beside the panel; the focus comes back to its opener ----
    /** A finder for an inspecting control, after any rebuild: by the attributes
     *  that name what it inspects, the choice it stands in, and its place among
     *  the controls naming the same unit there. */
    function finder(node) {
      const attrs = {};
      for (const name of ['data-inspect-choice', 'data-inspect-side', 'data-inspect-role', 'data-inspect-member', 'data-ref-side', 'data-ref-published', 'data-kept-copy-choice', 'data-ref-family', 'data-ref-id', 'data-inspect-family', 'data-inspect-id']) {
        attrs[name] = node.getAttribute(name);
      }
      const names = Object.keys(attrs);
      const within = (item) => { const row = item.closest('[data-choice-id]'); return row ? row.getAttribute('data-choice-id') : null; };
      const choice = within(node);
      const alike = () => Array.from(document.querySelectorAll('[data-inspect-choice], [data-inspect-ref], [data-inspect-family]'))
        .filter((item) => names.every((name) => item.getAttribute(name) === attrs[name]) && within(item) === choice);
      const place = alike().indexOf(node);
      return () => { const found = alike(); return found[place] || found[0]; };
    }
    function returnFocus() {
      const node = inspectionOpener ? inspectionOpener() : null;
      if (node && !node.disabled && !node.closest('[hidden], details:not([open]) > :not(summary)')) { node.focus(); }
    }
    document.addEventListener('click', (ev) => {
      const decided = ev.target.closest('[data-inspect-choice]');
      if (decided) {
        openFrom(decided, { type: 'inspect_choice', previewId: last.preview.preview_id, choiceId: decided.dataset.inspectChoice,
          ...(decided.dataset.inspectSide === undefined ? {} : { side: decided.dataset.inspectSide, role: decided.dataset.inspectRole }) });
        return;
      }
      const ref = ev.target.closest('[data-inspect-ref]');
      if (ref) {
        openFrom(ref, { type: 'inspect_ref', previewId: last.preview.preview_id,
          ...(ref.hasAttribute('data-ref-published') ? { published: true } : {}), family: ref.dataset.refFamily, id: ref.dataset.refId,
          name: ref.dataset.refName, ...(ref.dataset.refSide === undefined ? {} : { side: ref.dataset.refSide }) });
        return;
      }
      const inspect = ev.target.closest('[data-inspect-family]');
      if (inspect) {
        const native = inspect.dataset.inspectSide;
        openFrom(inspect, native === undefined
          ? { type: 'inspect_unit', checkpoint: inspect.dataset.inspectCheckpoint, family: inspect.dataset.inspectFamily,
              id: inspect.dataset.inspectId, name: inspect.dataset.inspectName, absentIncoming: inspect.dataset.absentIncoming === 'true' }
          : { type: 'inspect_side', side: native, family: inspect.dataset.inspectFamily, id: inspect.dataset.inspectId,
              name: inspect.dataset.inspectName, member: inspect.dataset.inspectMember });
        return;
      }
      const retry = ev.target.closest('[data-retry-push]');
      if (retry) { vscode.postMessage({ type: 'retry_push', attemptId: retry.dataset.retryPush }); }
    });

    // ---- origins ----
    function originHtml(origin, selected) {
      const status = origin.available
        ? '<span class="op-row-status ok" title="' + esc(T.available) + '">●</span>'
        : '<span class="op-row-status bad" title="' + esc(T.unavailable) + '">●</span>';
      const meta = [
        esc(origin.available ? T.available : T.unavailable),
        origin.folder ? esc(origin.folder) : esc(T.noFolder),
        origin.last_seen_at ? esc(fill(T.lastSeen, { time: origin.last_seen_at })) : esc(T.notSeen),
      ];
      return '<div class="op-row' + (selected ? ' sh-selected' : '') + '">' +
        '<div class="op-row-main">' +
          '<div class="op-row-head">' + status +
            '<button class="op-link-action op-row-title" data-act="select">' + esc(origin.label || origin.origin_id) + '</button>' +
            '<span class="muted">' + esc(origin.audience) + '</span>' +
            (!origin.available ? '<button class="op-link-action" data-act="rebind">' + esc(T.locateFolder) + '</button>' : '') +
            '<span class="op-row-hover-actions"><button class="op-link-action" data-act="detach">' + esc(T.detach) + '</button></span>' +
          '</div>' +
          '<div class="op-row-meta">' + meta.join(' · ') + '</div>' +
        '</div>' +
      '</div>';
    }
    el('origins').addEventListener('click', (ev) => {
      const button = ev.target.closest('[data-act]');
      const row = ev.target.closest('[data-key]');
      if (!button || !row || last?.busy) { return; }
      const originId = row.getAttribute('data-key');
      if (button.getAttribute('data-act') === 'select') {
        el('originMenu').open = false;
        vscode.postMessage({ type: 'select_origin', originId });
      } else if (button.getAttribute('data-act') === 'rebind') {
        vscode.postMessage({ type: 'rebind', originId });
      } else if (button.getAttribute('data-act') === 'detach') {
        vscode.postMessage({ type: 'detach', originId });
      }
    });
    function renderOrigins() {
      const origins = last.origins || [];
      const selected = origins.find(origin => origin.origin_id === last.selected);
      if (toolbarOrigin !== last.selected) {
        toolbarOrigin = last.selected;
        el('nameMenu').open = false;
      }
      const personal = selected?.audience === 'personal';
      el('originMenuTitle').textContent = selected?.label || 'Choose a share folder';
      el('originSymbol').innerHTML = !selected ? '${sharingIcon("folder")}' : personal ? '${sharingIcon("person")}' : '${sharingIcon("people")}';
      el('originAudience').textContent = selected ? (personal ? 'Personal' : 'Collaborators') : '';
      const status = el('originAvailability');
      status.hidden = !selected;
      status.dataset.available = String(!!selected?.available && !last.loadErrors.origins);
      status.textContent = last.loadErrors.origins ? 'Not connected' : !selected?.available ? 'Folder not found'
        : selected.last_seen_at ? 'Checked ' + window.OPSharing.relativeDate(selected.last_seen_at) : 'Available';
      status.title = selected?.last_seen_at ? new Date(selected.last_seen_at).toLocaleString() : '';
      el('nameMenu').hidden = !selected;
      el('nameMenuTitle').classList.toggle('unset', !last.collaboratorName);
      el('nameMenuTitle').innerHTML = last.collaboratorName
        ? '<span>Pushing as <b>' + esc(last.collaboratorName) + '</b></span>${sharingIcon("pencil")}'
        : '${sharingIcon("person")}Set your name…';
      for (const id of ['moreName', 'moreLocate', 'moreDetach']) {
        el(id).hidden = !selected;
        el(id).disabled = !!last.busy || !!last.resolvingAnswers;
      }
      el('originsError').hidden = !last.loadErrors.origins;
      el('originsError').textContent = last.loadErrors.origins || '';
      el('originsEmpty').hidden = origins.length > 0 || !!last.loadErrors.origins;
      el('sharingFirstRun').hidden = origins.length > 0 || !!last.loadErrors.origins;
      OPKeyedList.render(el('origins'), origins.map((origin) => ({
        id: origin.origin_id,
        html: originHtml(origin, origin.origin_id === last.selected),
      })), { flash: rendered });
      renderOutcome('origins');
    }

    // ---- draft ----
    function dispositionHtml(unit) {
      const events = [];
      for (const sub of unit.substitutions || []) {
        events.push(esc(sub.family) + ' ' + plainName({ id: sub.from, name: sub.from_name }) + ' → ' + plainName({ id: sub.to, name: sub.to_name }));
      }
      for (const removal of unit.removals || []) {
        events.push(esc(removal.family) + ' ' + plainName(removal) + ': ' + esc(removal.decision));
      }
      return '<li data-unit="' + esc(unit.family + ':' + unit.id) + '">' + esc(unit.family) + ' ' + plainName(unit) + ': ' + esc(unit.disposition) +
        (events.length ? '<ul><li>' + events.join('</li><li>') + '</li></ul>' : '') + '</li>';
    }
    function draftCheckpointRef(id) {
      if (!(last.checkpoints || []).some((row) => row.checkpoint_id === id)) { return checkpointRef(id); }
      return '<button type="button" class="sh-home-link" data-home-act="select" data-id="' + esc(id) + '" title="' + esc(id) + '">' +
        esc(checkpointText(id)) + '</button>';
    }
    function draftTime(value, label) {
      const time = Date.parse(value || '');
      if (!Number.isFinite(time)) { return ''; }
      return '<time datetime="' + esc(value) + '" title="' + esc(new Date(time).toLocaleString()) + '">' +
        esc(fill(label, { time: window.OPSharing.relativeDate(value) })) + '</time>';
    }
    function pendingHtml(source) {
      const open = expandedSources.has(source.pending_source_id);
      const units = source.units || [];
      const keys = (source.scope || []).map((key) => T.scopeKeys[key] || key);
      const role = source.research_published ? T.draftScopeRemaining : source.kind === 'units' ? T.draftCarried : T.draftPull;
      const help = source.research_published ? T.draftScopeRemainingHelp : source.kind === 'units' ? T.draftCarriedHelp : T.draftPullHelp;
      const meta = [
        '<span title="' + esc(help) + '">' + esc(role) + '</span>',
        source.revisit ? esc(T.draftRevisited) : '',
        esc(keys.join(', ')),
        draftTime(source.considered_at, T.draftSourceTime),
      ].filter(Boolean);
      const decisions = units.length === 1 ? T.draftOneDecision : fill(T.draftDecisionCount, { count: units.length });
      const disclosure = units.length ? '<button type="button" class="sh-home-link sh-home-source-disclosure" data-act="expand" aria-expanded="' + open +
        '" aria-label="' + esc(fill(T.draftSourceDetails, { decisions, checkpoint: checkpointText(source.source) })) + '">' +
        '<span class="op-row-chevron" aria-hidden="true">▸</span>' + esc(decisions) + '</button>' : '';
      return '<div class="op-row' + (open ? ' expanded' : '') + '">' +
        '<div class="sh-home-source-head"><span class="op-row-title">' + draftCheckpointRef(source.source) + '</span>' + disclosure + '</div>' +
        '<div class="op-row-meta">' + meta.join(' · ') + '</div>' +
        (units.length ? '<div class="op-row-detail"><ul>' + units.map(dispositionHtml).join('') + '</ul></div>' : '') +
      '</div>';
    }
    function toggleSource(id) {
      if (expandedSources.has(id)) { expandedSources.delete(id); } else { expandedSources.add(id); }
      renderDraft();
    }
    el('pendingSources').addEventListener('click', (ev) => {
      const head = ev.target.closest('[data-act="expand"]');
      const row = ev.target.closest('[data-key]');
      if (!head || !row) { return; }
      toggleSource(row.getAttribute('data-key'));
      row.querySelector('[data-act="expand"]')?.focus({ preventScroll: true });
    });
    keyToggle('pendingSources', toggleSource);

    el('scopeChoices').addEventListener('change', () => {
      const next = Array.from(el('scopeChoices').querySelectorAll('input[data-scope-key]:checked'))
        .map((input) => input.getAttribute('data-scope-key'));
      vscode.postMessage({ type: 'set_scope', scope: next });
    });
    function renderDraftScope(draft) {
      el('scope').hidden = !draft;
      const ceiling = draft?.scope_ceiling || [];
      const host = el('scopeChoices');
      const options = ceiling.map((key) => '<label><input type="checkbox" data-scope-key="' + esc(key) + '" /> ' + esc(T.scopeKeys[key] || key) + '</label>');
      el('scopeResearch').textContent = draft?.scope?.length ? T.draftScopeResearch : T.researchOnly;
      host.hidden = !ceiling.length;
      setHtml(host, options.join(''));
      for (const input of host.querySelectorAll('input[data-scope-key]')) {
        input.checked = (draft.scope || []).includes(input.dataset.scopeKey);
        input.disabled = !!last.busy || !!last.resolvingAnswers;
      }
    }
    function draftBaseHtml(base) {
      if (!base) { return '<p class="sh-home-muted">' + esc(T.draftNoBase) + '</p>'; }
      const id = base.checkpoint_id;
      const origin = (last.origins || []).find((origin) => origin.origin_id === last.selected);
      const canCompare = origin?.available && !last.loadErrors.origins && !last.loadErrors.checkpoints &&
        (last.checkpoints || []).some((row) => row.checkpoint_id === id && row.arrival === 'complete');
      const compare = canCompare ? '<button type="button" class="sh-home-link sh-home-draft-compare" data-home-act="diff" data-id="' + esc(id) + '"' +
        (last.busy || last.resolvingAnswers ? ' disabled' : '') + '>${sharingIcon("swap")}' + esc(T.draftCompareBase) + '</button>' : '';
      const adopted = draftTime(base.adopted_at, T.draftAdopted);
      return '<div class="sh-home-draft-base"><span class="sh-home-reference-role">' + esc(T.draftBase) + '</span>' + draftCheckpointRef(id) +
        (adopted ? '<span class="sh-home-muted">' + adopted + '</span>' : '') + compare + '</div>';
    }
    function renderDraft() {
      const zone = el('draftZone');
      zone.hidden = !last.selected;
      const draft = last.draft;
      el('draftError').hidden = !last.loadErrors.draft;
      el('draftError').textContent = last.loadErrors.draft || '';
      renderOutcome('draft');
      setHtml(el('draft'), draft ? draftBaseHtml(draft.base) : last.loadErrors.draft ? '' : '<p class="sh-home-muted">' + esc(T.draftUnavailable) + '</p>');
      const sources = draft?.pending_sources || [];
      el('pendingHeading').hidden = !sources.length;
      el('pendingEmpty').hidden = !draft || sources.length > 0;
      OPKeyedList.render(el('pendingSources'), sources.map((source) => ({
        id: source.pending_source_id,
        html: pendingHtml(source),
      })), { flash: !!draft && rendered, fade: !!draft });
      renderDraftScope(draft);
    }

    // ---- preview ----
    function valueText(value) {
      return typeof value === 'string' ? value : JSON.stringify(value);
    }
    /** One section of the summary, collapsed until opened, with its count. */
    function listBlock(part, title, items) {
      if (!items.length) { return ''; }
      return '<details class="sh-plan" data-plan="' + esc(part) + '">' +
        '<summary class="sh-sub">' + esc(fill(T.listHeading, { title: title, count: items.length })) + '</summary>' +
        '<ul>' + items.map((item) => '<li>' + item + '</li>').join('') + '</ul></details>';
    }
    function concernText(preview, entry) {
      if (entry.side !== undefined) {
        return sideCode(entry.side) + ': ' + esc(entry.reason == null ? '' : entry.reason);
      }
      return esc(entry.cause || '') + (entry.source ? ' ' + sideCode(entry.source) : '') +
        (entry.counterpart ? ' ' + refButton(keyed(preview, 'node:' + entry.counterpart)) : '');
    }
    /** One node's trust selection: what the result takes, the side selected,
     *  each participating copy's candidate, and the concern evidence kept. */
    function assessmentItem(preview, uid, a) {
      const head = refButton(keyed(preview, 'node:' + uid)) + ': ' + esc(a.review_state == null ? '' : a.review_state) +
        (a.locked ? ' · ' + esc(T.locked) : '') +
        (a.selected ? ' · ' + esc(T.selectedSide) + ' ' + sideCode(a.selected) : '') +
        (a.concern ? ' · ' + esc(T.concern) + ': ' + esc(a.concern.reason == null ? '' : a.concern.reason) : '');
      const candidates = Object.keys(a.candidates || {}).map((side) => {
        const c = a.candidates[side];
        return sideCode(side) + ' ' + esc(c.review_state == null ? '' : c.review_state) +
          (c.locked ? ' ' + esc(T.locked) : '') + (c.applies ? ' (' + esc(T.applies) + ')' : '');
      });
      const concerns = (a.concerns || []).map((entry) => concernText(preview, entry));
      return head +
        (candidates.length ? '<div class="sh-line"><span class="muted">' + esc(T.candidates) + '</span>' + candidates.join(' · ') + '</div>' : '') +
        (concerns.length ? '<div class="sh-line"><span class="muted">' + esc(T.concerns) + '</span>' + concerns.join('; ') + '</div>' : '');
    }
    function nonOrderedItem(preview, key, entry) {
      const values = (side) => {
        const picked = (entry.candidates || {})[side] || {};
        return (entry.fields || Object.keys(picked)).map((field) => esc(field) + '=' + esc(valueText(picked[field]))).join(' ');
      };
      return refButton(keyed(preview, key)) +
        (entry.selected ? ' · ' + esc(T.selectedSide) + ' ' + sideCode(entry.selected) : '') +
        '<div class="sh-line"><span class="muted">' + esc(T.candidates) + '</span>' +
        Object.keys(entry.candidates || {}).map((side) => sideCode(side) + ' ' + values(side)).join(' · ') + '</div>';
    }
    /** The side a plan's identity events belong to: a preview's one incoming side. */
    function incoming(preview) {
      const sources = (preview.plan && preview.plan.sources) || [];
      return esc(sources.length ? sideText(sources[0]) : '');
    }
    /** A label rename in words: the incoming unit, the name it arrives under,
     *  and the reader's unit that keeps the name it carried; or a unit of the
     *  reader's and the label the result gives it. Each name opens its unit. */
    function renameItem(preview, rename) {
      const unit = (name) => refButton({ family: rename.family, id: rename.id, name: name });
      if (rename.held) {
        return '<span data-rename data-held>' + sentence(T.renameYours, { from: unit(rename.from), to: unit(rename.to) }) + '</span>';
      }
      return '<span data-rename>' + sentence(rename.holder ? T.renameHeld : T.renameArrives, Object.assign({
        side: incoming(preview), from: unit(rename.from), to: unit(rename.to),
      }, rename.holder ? { holder: refButton(rename.holder) } : {})) + '</span>';
    }
    /** A substitution in words: the side's unit continues one of the reader's,
     *  or arrives under a name of its own. */
    function substitutionItem(preview, sub) {
      const to = refButton({ family: sub.family, id: sub.to, name: sub.to_name });
      // The side's unit under its own identity, as its checkpoint holds it.
      const from = refButton({family: sub.family, id: sub.from, name: sub.from_name, published: true});
      return '<span data-substitution data-continues="' + (sub.continues ? 'true' : 'false') + '">' +
        sentence(sub.continues ? T.substitutionContinues : T.substitutionArrives, { side: incoming(preview), from: from, to: to }) + '</span>';
    }
    /** The trust selection, non-ordered values, identity events and removals. */
    function planHtml(preview) {
      const plan = preview.plan || {};
      const assessments = plan.assessments || {};
      const nonOrdered = plan.non_ordered || {};
      const renames = plan.renames || Object.keys(plan.label_renames || {}).map((key) => {
        const ref = keyed(preview, key);
        return { family: ref.family, id: ref.id, from: ref.name || ref.id, to: plan.label_renames[key], holder: null };
      });
      return [
        listBlock('assessments', T.trustHeading, Object.keys(assessments).sort().map((uid) => assessmentItem(preview, uid, assessments[uid]))),
        listBlock('non_ordered', T.nonOrderedHeading, Object.keys(nonOrdered).sort().map((key) => nonOrderedItem(preview, key, nonOrdered[key]))),
        listBlock('substitutions', T.substitutionsHeading, (plan.substitutions || []).map((sub) => substitutionItem(preview, sub))),
        listBlock('label_renames', T.renamesHeading, renames.map((rename) => renameItem(preview, rename))),
        listBlock('removals', T.removalsHeading, (plan.removals || []).map((removal) => refButton(removal) + ': ' + esc(removal.decision))),
      ].join('');
    }
    /** Show a few named changes in the dock and list the rest in one disclosure. */
    function changeBlock(part, title, refs) {
      if (!refs.length) { return ''; }
      const visibleCount = 2;
      const list = (items) => '<ul>' + items.map((ref) => '<li>' +
        refButton(ref, ref.name && ref.name !== ref.id ? ref.name + ' · ' + ref.id : ref.id) + '</li>').join('') + '</ul>';
      const extra = refs.slice(visibleCount);
      const heading = fill(T.listHeading, { title, count: refs.length });
      const more = fill(T.reviewDock.moreChanges, { count: extra.length });
      return '<div class="sh-plan sh-plan-changes" data-plan="' + esc(part) + '"><h3 class="sh-sub">' + esc(heading) + '</h3>' +
        list(refs.slice(0, visibleCount)) + (extra.length ?
          '<details data-plan-more="' + esc(part) + '"><summary aria-label="' +
          esc(heading + ' · ' + more) + '">' + esc(more) + '</summary>' + list(extra) + '</details>' : '') + '</div>';
    }
    function changesHtml(preview) {
      const plan = preview.plan || {};
      const writes = Object.keys(plan.writes || {}).sort().map((key) => keyed(preview, key));
      // Put changed items ahead of the history records describing their changes.
      writes.sort((a, b) => Number(a.family === 'change_event') - Number(b.family === 'change_event'));
      return changeBlock('writes', T.writesHeading, writes) + changeBlock('deletions', T.deletionsHeading, plan.deletions || []) ||
        '<div class="muted sh-plan">' + esc(T.reviewDock.noChanges) + '</div>';
    }
    /** The base, the scope and the trust policy the preview was prepared under. */
    function basicsHtml(preview) {
      return line(T.base, preview.base ? checkpointRef(preview.base) : esc(T.noBase)) +
        line(T.scopeHeading, esc((preview.scope || []).map(key => T.scopeKeys[key] || key).join(', ') || T.researchOnly)) +
        line(T.trustPolicy, esc(policyName(preview.trust_policy)) +
          (preview.prefer_source ? ' · ' + esc(T.preferSource) + ' ' + sideCode(preview.prefer_source) : ''));
    }
    /** What the preview was decided against, and what it would install. */
    function factsHtml(preview) {
      const facts = [];
      if (preview.comparison) {
        facts.push(line(T.compared, (preview.comparison.research || []).map(checkpointRef).join(', ') || esc(T.noBase)));
        if (preview.comparison.ambiguous) { facts.push(line('', '<strong data-ambiguous>' + esc(T.ambiguous) + '</strong>')); }
      }
      return facts.join('') + planHtml(preview);
    }
    function setPlanHtml(host, html) {
      if (host.__opHtml === html) { return; }
      const folds = () => host.querySelectorAll('details[data-plan], details[data-plan-more]');
      const key = (fold) => fold.dataset.planMore || fold.dataset.plan;
      for (const fold of folds()) {
        if (fold.open) { openSections.add(key(fold)); } else { openSections.delete(key(fold)); }
      }
      setHtml(host, html);
      for (const fold of folds()) { fold.open = openSections.has(key(fold)); }
    }
    /** The warning a preview of a checkpoint whose database was changed
     *  outside OpenPhysics carries, in the daemon's words; its apply asks. */
    function databaseHtml(preview) {
      const parts = [];
      if (preview.database_modified) {
        parts.push('<div class="warnings" data-database-modified>' + esc(preview.database_warning || T.databaseModified) + '</div>');
      }
      const read = preview.modified_checkpoints || [];
      if (read.length) {
        parts.push('<div class="warnings" data-modified-reads>' + esc(T.modifiedReads) + '<ul>' +
          read.map((item) => '<li data-modified-read="' + esc(item.checkpoint_id) + '">' + esc(item.warning) + '</li>').join('') +
          '</ul></div>');
      }
      return parts.join('');
    }
    /** The running-agents warning every preview carries: the plain sentence,
     *  or, where Goals were in flight or main sessions in a turn when the
     *  preview was taken, the emphatic one naming each. */
    function agentsHtml(preview) {
      const running = preview.running_agents || {};
      const goals = running.goals || [];
      const sessions = running.main_sessions || [];
      const name = operation(preview.operation);
      if (!goals.length && !sessions.length) {
        return '<div class="sh-agents" data-agents="none">' + esc(fill(T.agentsWarning, { operation: name })) + '</div>';
      }
      const items = goals.map((goal) =>
        '<li data-agent-goal="' + esc(goal.id) + '">' + esc(fill(T.agentsGoal, { label: goal.label, id: goal.id })) + '</li>')
        .concat(sessions.map((session) =>
          '<li data-agent-session="' + esc(session) + '">' + esc(fill(T.agentsSession, { id: session })) + '</li>'));
      return '<div class="warnings sh-agents" data-agents="running"><strong>' + esc(fill(T.agentsRunning, { operation: name })) +
        '</strong><ul>' + items.join('') + '</ul></div>';
    }
    /** Replace a host's markup only when it changed, so an unchanged block keeps
     *  what the user opened in it. */
    function setHtml(host, html) {
      if (host.__opHtml !== html) {
        host.innerHTML = html;
        host.__opHtml = html;
      }
    }

    function policyName(policy) { return (T.policies && T.policies[policy]) || policy; }
    /** The trust policy control: the four policies, and under prefer_source the
     *  incoming side to prefer; Prepare again prepares the shown preview under
     *  them. Built once per preview and policy, so a selection being made
     *  survives an unrelated update. */
    function renderPolicyControl(preview) {
      const host = el('policyControl');
      const sides = (preview.plan && preview.plan.sources) || [];
      const signature = JSON.stringify([preview.origin_id, preview.operation, preview.checkpoint_id, preview.revisit,
        preview.trust_policy, preview.prefer_source, sides]);
      if (host.__opSignature !== signature) {
        host.__opSignature = signature;
        host.innerHTML = '';
        const label = document.createElement('label');
        label.textContent = T.trustPolicy + ' ';
        const policy = document.createElement('select');
        policy.id = 'policySelect';
        for (const name of POLICIES) {
          const option = document.createElement('option');
          option.value = name;
          option.textContent = policyName(name);
          policy.appendChild(option);
        }
        policy.setAttribute('aria-describedby', 'policyHint');
        policy.value = preview.trust_policy;
        label.appendChild(policy);
        host.appendChild(label);
        const sideLabel = document.createElement('label');
        sideLabel.id = 'preferSourceLabel';
        sideLabel.textContent = T.preferSource + ' ';
        const side = document.createElement('select');
        side.id = 'preferSourceSelect';
        for (const source of sides) {
          const option = document.createElement('option');
          option.value = source;
          option.textContent = sideText(source);
          option.title = source;
          side.appendChild(option);
        }
        side.value = preview.prefer_source && sides.includes(preview.prefer_source) ? preview.prefer_source : (sides[0] || '');
        sideLabel.appendChild(side);
        host.appendChild(sideLabel);
        const again = document.createElement('button');
        again.id = 'preparePolicy';
        again.className = 'secondary';
        again.textContent = T.preparePolicy;
        again.addEventListener('click', () => vscode.postMessage({
          type: 'prepare_policy',
          policy: policy.value,
          preferSource: policy.value === 'prefer_source' ? side.value : undefined,
        }));
        host.appendChild(again);
        const hint = document.createElement('span');
        hint.id = 'policyHint';
        hint.className = 'muted';
        host.appendChild(hint);
        policy.addEventListener('change', () => settlePolicyControl(last.preview));
        side.addEventListener('change', () => settlePolicyControl(last.preview));
      }
      for (const option of el('preferSourceSelect').options) { option.textContent = sideText(option.value); }
      settlePolicyControl(preview);
    }
    /** The side selector shows under prefer_source only; Prepare again is live
     *  when the selection differs from the preview's and names a side where it
     *  must. */
    function settlePolicyControl(preview) {
      const policy = el('policySelect');
      const side = el('preferSourceSelect');
      const preferring = policy.value === 'prefer_source';
      el('preferSourceLabel').hidden = !preferring;
      el('policyHint').textContent = T.reviewDock.trustHints[policy.value] || '';
      const changed = policy.value !== preview.trust_policy ||
        (preferring && side.value !== (preview.prefer_source || ''));
      const waiting = !!(last && (last.busy || last.resolvingAnswers));
      el('preparePolicy').disabled = waiting || !changed || (preferring && !side.value);
      policy.disabled = waiting;
      side.disabled = waiting;
    }

    /** Each set of conflicting answers the plan names, every choice of it by
     *  its kind and its units: none of them applies until answered again. */
    function conflictsHtml(preview) {
      const sets = (preview.plan && preview.plan.conflicts) || [];
      if (!sets.length) { return ''; }
      const byId = new Map((preview.choices || []).map((choice) => [choice.choice_id, choice]));
      const items = sets.map((ids) => '<li data-conflict>' + ids.map((id) => {
        const choice = byId.get(id);
        if (!choice) { return '<code>' + esc(id) + '</code>'; }
        return '<span data-conflict-choice="' + esc(id) + '">' + esc(choice.kind) + ' ' + refButton(choice.unit) +
          (choice.related ? ' → ' + refButton(choice.related) : '') + '</span>';
      }).join('; ') + '</li>');
      return '<div class="warnings" data-conflicts><strong>' + esc(T.conflictsHeading) + '</strong><ul>' +
        items.join('') + '</ul></div>';
    }
    /** The ids of every choice a set of conflicting answers names. */
    function conflictingIds(preview) {
      const ids = new Set();
      for (const set of (preview.plan && preview.plan.conflicts) || []) {
        for (const id of set) { ids.add(id); }
      }
      return ids;
    }
    function reviewKind(kind) { return kind === 'alternatives' ? 'Versions differ' : Object.hasOwn(T.reviewKinds, kind) ? T.reviewKinds[kind] : kind; }
    function reviewFamily(family) { return family === 'node' ? 'Result' : String(family || '').replace(/_/g, ' '); }
    function optionText(value) {
      return Object.hasOwn(T.reviewOptionNames, value) ? T.reviewOptionNames[value] : sideText(value);
    }
    function optionCollaborator(value) {
      const side = (last.preview?.sides || []).find((entry) => entry.side === value);
      if (side?.collaborator_name) { return side.collaborator_name; }
      const match = /:([0-9a-f]{64})$/.exec(String(value || ''));
      const checkpoint = match && (last.checkpoints || []).find((entry) => entry.checkpoint_id === match[1]);
      return checkpoint?.collaborator_name;
    }
    function rowOptionText(value) {
      return optionCollaborator(value) || optionText(value);
    }
    function chosenAnswer(choice) {
      return Object.hasOwn(last.answers || {}, choice.choice_id) ? last.answers[choice.choice_id] : choice.selected;
    }
    function selectReviewChoice(id, retry) {
      if (!id) { return; }
      vscode.postMessage({ type: 'select_review_choice', choiceId: id, previewId: last.preview.preview_id, ...(retry ? { retry: true } : {}) });
    }
    function choiceRow(choice, gone, open, conflicting) {
      const item = document.createElement(gone ? 'div' : 'button');
      item.className = 'sh-review-choice-row' + (gone ? ' sh-gone' : open ? ' sh-open' : '');
      item.dataset.choiceId = choice.choice_id;
      item.dataset.kind = choice.kind;
      if (gone) { item.dataset.gone = ''; }
      if (!gone) {
        item.type = 'button';
        item.addEventListener('click', () => selectReviewChoice(choice.choice_id));
      }
      const chosen = chosenAnswer(choice);
      const status = gone ? '<span data-gone-note>' + esc(T.choiceGone) + '</span>'
        : conflicting ? '<strong data-conflicting' + (open ? ' data-unresolved' : '') + '>' + esc(T.conflicting) + '</strong>'
        : open ? '<strong data-unresolved>Decide</strong>'
        : chosen != null ? esc(rowOptionText(chosen)) : '';
      item.setAttribute('aria-label', [nameOf(choice.unit), reviewKind(choice.kind), gone ? T.choiceGone : conflicting ? T.conflicting : open ? T.unresolved : chosen != null ? optionText(chosen) : ''].filter(Boolean).join(' · '));
      item.innerHTML = '<span class="sh-review-choice-mark" aria-hidden="true"></span><span class="sh-review-choice-name" title="' + esc(nameOf(choice.unit) + ' · ' + choice.unit.id) + '">' +
        bdi(esc(nameOf(choice.unit))) + '<small>' + esc(reviewKind(choice.kind)) + '</small></span><span class="sh-review-choice-status" title="' + esc(chosen != null ? optionText(chosen) : open ? T.unresolved : gone ? T.choiceGone : '') + '">' + status + '</span>';
      return item;
    }
    /** Keep the existing keyed list and its focus while updating answers or raising questions. */
    function renderChoices(preview) {
      const host = el('choices');
      const open = new Set(last.open || []);
      const conflicting = last.previewDirty ? new Set() : conflictingIds(preview);
      const byId = new Map(preview.choices.map((choice) => [choice.choice_id, choice]));
      const gone = last.goneChoices || {};
      const selected = last.reviewChoice?.id;
      const current = new Map(Array.from(host.querySelectorAll('[data-choice-id]'), row => [row.dataset.choiceId, row]));
      const headings = new Map(Array.from(host.querySelectorAll('[data-group-start]'), heading => [heading.dataset.groupStart, heading]));
      const wanted = [];
      let previousGroup;
      const hasAnswers = Object.keys(last.answers || {}).length > 0 || Object.keys(preview.answers || {}).length > 0;
      for (const id of last.choiceOrder || []) {
        const retired = !byId.has(id);
        const choice = retired ? gone[id] : byId.get(id);
        if (!choice) { continue; }
        const answer = chosenAnswer(choice);
        // Keep a question in place after it is answered. A newly raised question
        // may split a run of preselected choices and stays beside its cause.
        const inDecisions = open.has(id) || conflicting.has(id) || choice.default === null ||
          (choice.default === undefined && (choice.selected == null || current.get(id)?.dataset.choiceGroup === 'decisions'));
        const group = inDecisions ? 'decisions' : 'selected';
        if (group !== previousGroup) {
          const heading = headings.get(id) || document.createElement('h3');
          heading.className = 'sh-sub sh-review-group';
          heading.dataset.groupStart = id;
          heading.textContent = !inDecisions ? T.alreadySelected : hasAnswers || !open.size ? T.yourDecisions : T.needsYourDecision;
          wanted.push(heading);
          headings.delete(id);
          previousGroup = group;
        }
        const signature = JSON.stringify([choice.unit, choice.kind, retired, open.has(id), conflicting.has(id), answer, optionText(answer), rowOptionText(answer)]);
        let row = current.get(id);
        if (!row || row.__opSignature !== signature) {
          const focused = row === document.activeElement;
          const replacement = choiceRow(choice, retired, open.has(id), conflicting.has(id));
          replacement.__opSignature = signature;
          if (row) { row.replaceWith(replacement); }
          row = replacement;
          if (focused && !retired) { row.focus({ preventScroll: true }); }
        }
        row.dataset.choiceGroup = group;
        if (!retired) { row.setAttribute('aria-current', String(id === selected)); }
        current.delete(id);
        wanted.push(row);
      }
      for (const row of current.values()) { row.remove(); }
      for (const heading of headings.values()) { heading.remove(); }
      wanted.forEach((row, index) => {
        if (host.children[index] !== row) { host.insertBefore(row, host.children[index] || null); }
      });
      host.closest('.sh-review-nav').hidden = wanted.length === 0;
      if (host.__opSelected !== selected) {
        host.__opSelected = selected;
        wanted.find((row) => row.dataset.choiceId === selected)?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
      }
    }
    function choiceLink(choice, ref) {
      return '<button class="op-link-action" data-inspect-choice="' + esc(choice.choice_id) + '" title="' + esc(ref.id) + '">' +
        bdi(esc(nameOf(ref))) + '</button>';
    }
    function reviewTitleHtml(choice) {
      return '<h3>' + choiceLink(choice, choice.unit) + '</h3><span class="muted">' + esc(reviewFamily(choice.unit.family)) +
        '</span><span class="muted">' + esc(reviewKind(choice.kind)) + '</span>' +
        (choice.fields.length > 1 ? '<div class="sh-line muted">' + esc(fill(T.decisionFields, {
          fields: choice.fields.map(field => window.OPSharing.sharingFieldLabel(field, choice.unit.family)).join(', '),
        })) + '</div>' : '') +
        (choice.contribution ? '<span class="sh-review-ref">' + refButton(choice.contribution) + '</span>' : '') +
        (choice.related ? '<span class="sh-review-ref">→ ' + refButton(choice.related) + '</span>' : '');
    }
    /** Collaborator names for the offered checkpoints, disambiguated when shared. */
    function decisionSources(choice) {
      const known = new Set([...(choice.sources || []), ...(last.preview.plan?.sources || []),
        ...(last.preview.sides || []).map((side) => side.side)]);
      const sources = choice.options.filter((option) => option !== 'workspace' && known.has(option));
      const names = sources.map((source) => {
        const name = optionCollaborator(source) || T.reviewDock.unnamedSource;
        const letters = Array.from(name);
        return letters.length > 22 ? letters.slice(0, 21).join('') + '…' : name;
      });
      return new Map(sources.map((source, index) => {
        const name = names[index];
        if (names.indexOf(name) === names.lastIndexOf(name)) { return [source, name]; }
        const number = names.slice(0, index + 1).filter((other) => other === name).length;
        return [source, fill(T.reviewDock.numberedSource, { source: name, number })];
      }));
    }
    function decisionOption(choice, option, sources) {
      const text = T.reviewDock;
      if (option === 'kept_flagged' && choice.unit.family !== 'node') { return text.keepRecord; }
      if (Object.hasOwn(text.answerOptions, option)) { return text.answerOptions[option]; }
      const kind = choice.kind;
      const versionChoice = kind === 'update' || kind === 'alternatives';
      if (option === 'workspace') {
        if (versionChoice) { return text.keepWorkspace; }
        if (Object.hasOwn(text.workspaceOptions, kind)) { return text.workspaceOptions[kind]; }
      }
      const source = sources.get(option);
      const use = versionChoice ? text.version : Object.hasOwn(text.sourceOptions, kind) ? text.sourceOptions[kind] : null;
      if (source && use) { return { label: fill(use.label, { source }), hint: use.hint }; }
      return { label: source || optionText(option), hint: text.otherAnswer };
    }
    function decisionMarkup(choice, chosen, defaultAnswer) {
      const question = Object.hasOwn(T.reviewQuestions, choice.kind) ? T.reviewQuestions[choice.kind] : T.reviewDock.otherQuestion;
      const group = '<div class="sh-review-question" id="reviewQuestion">' + esc(question) + '</div>';
      const sources = decisionSources(choice);
      const options = choice.options.map((option, index) => {
        const { label, hint } = decisionOption(choice, option, sources);
        const identity = sources.has(option) ? sideText(option) : '';
        const isDefault = option === defaultAnswer;
        const accessibleLabel = [label, identity === label ? '' : identity, isDefault ? T.reviewDefault : ''].filter(Boolean).join(' · ');
        return '<label title="' + esc(option) + '"><input type="radio" name="reviewAnswer" data-option="' +
          esc(option) + '" aria-label="' + esc(accessibleLabel) + '" aria-describedby="reviewOptionHint' + index + '"' +
          (option === chosen ? ' checked' : '') + ' /><span class="sh-review-option-copy"><span class="sh-review-option-heading">' +
          '<span class="sh-review-option-label" title="' + esc(identity || label) + '">' + esc(label) + '</span>' +
          (isDefault ? '<small class="muted" data-default>' + esc(T.reviewDefault) + '</small>' : '') + '</span>' +
          '<small class="muted sh-review-option-hint" id="reviewOptionHint' + index + '" title="' + esc(hint) + '">' + esc(hint) +
          '</small></span></label>';
      });
      if (choice.kind === 'label') {
        const label = chosen && !choice.options.includes(chosen) ? chosen : choice.unit.becomes || choice.unit.name || '';
        options.push('<label class="sh-review-custom">' + esc(T.copyName) + '<input type="text" data-label-answer value="' +
          esc(label) + '" placeholder="' + esc(T.labelAnswer) + '" /></label>');
      }
      const withheld = choice.keep_both_withheld === true && !choice.options.includes('keep_both');
      return group + '<div class="sh-review-options" role="radiogroup" aria-labelledby="reviewQuestion"' +
        (withheld ? ' aria-describedby="keepBothWithheld"' : '') + '>' + options.join('') + '</div>' +
        (withheld ? '<div class="sh-review-unavailable" data-keep-both-withheld aria-disabled="true" role="note" id="keepBothWithheld">' +
          '<span class="sh-review-option-copy"><span class="sh-review-option-heading"><span class="sh-review-option-label">' +
          esc(T.reviewDock.answerOptions.keep_both.label) + '</span></span><small class="muted sh-review-option-hint">' +
          esc(T.keepBothWithheld) + '</small></span></div>' : '');
    }
    function renderDecision(choice, chosen) {
      const host = el('reviewDecision');
      const answer = choice?.default === undefined && choice && !Object.hasOwn(last.preview.answers || {}, choice.choice_id)
        ? choice.selected : choice?.default;
      const markup = choice ? decisionMarkup(choice, chosen, answer) : '';
      if (host.__opChoice !== choice?.choice_id || host.__opMarkup !== markup) {
        const active = host.contains(document.activeElement) ? document.activeElement : null;
        const previous = host.__opChoice;
        const same = previous === choice?.choice_id;
        const option = active?.dataset.option;
        const label = active?.hasAttribute('data-label-answer');
        const typed = same && label && active.value !== active.__opSent
          ? { value: active.value, start: active.selectionStart, end: active.selectionEnd } : null;
        if (same && label) { active.__opReplaced = true; }
        host.__opChoice = choice?.choice_id;
        host.__opMarkup = markup;
        host.innerHTML = markup;
        if (choice) {
          const send = (answer) => {
            anchor = { id: choice.choice_id };
            vscode.postMessage({ type: 'answer', choiceId: choice.choice_id, answer });
          };
          for (const radio of host.querySelectorAll('input[data-option]')) {
            radio.addEventListener('change', () => { if (radio.checked) { send(radio.dataset.option); } });
          }
          const custom = host.querySelector('[data-label-answer]');
          if (custom) {
            custom.__opSent = custom.value;
            const commit = () => {
              if (custom.__opReplaced || custom.value === custom.__opSent) { return; }
              custom.__opSent = custom.value;
              send(custom.value);
            };
            custom.addEventListener('change', commit);
            custom.addEventListener('blur', commit);
            if (label && same) {
              if (typed) { custom.value = typed.value; }
              custom.focus({ preventScroll: true });
              if (typed) { custom.setSelectionRange(typed.start, typed.end); }
            }
          }
          if (option && same) {
            Array.from(host.querySelectorAll('[data-option]')).find((input) => input.dataset.option === option)?.focus({ preventScroll: true });
          }
        }
      }
      for (const input of host.querySelectorAll('input')) { input.disabled = !!last.busy; }
    }
    function consecutiveChoice(choice) {
      const ordered = last.choiceOrder || [];
      const open = new Set(last.open || []);
      const index = ordered.indexOf(choice?.choice_id);
      return [...ordered.slice(index + 1), ...ordered.slice(0, Math.max(0, index))].find((id) => open.has(id));
    }
    function renderReviewEvidence(preview) {
      const request = last.reviewChoice;
      const choice = preview.choices.find((row) => row.choice_id === request?.id);
      const chosen = choice ? chosenAnswer(choice) : null;
      const canInspect = last.reviewInteractive;
      const title = el('reviewTitle');
      const host = el('reviewEvidence');
      if (host.__opChoice !== request?.id) {
        el('reviewScroll').scrollTop = 0;
        host.__opChoice = request?.id;
      }
      const consequences = [];
      if (choice && canInspect && choice.unit.becomes) {
        consequences.push('<div class="sh-line" data-becomes>' +
          sentence(T.becomes, { name: choiceLink(choice, choice.unit), label: esc(choice.unit.becomes) }) + '</div>');
      }
      if (choice && canInspect && chosen === 'keep_both' && choice.copies?.length) {
        consequences.push('<div class="sh-line" data-kept-both>' +
          sentence(T.keptBoth, { workspace: choiceLink(choice, choice.unit),
            copy: choice.copies.map((ref) => refButton(ref, ref.id, choice.choice_id)).join(', ') }) + '</div>');
      }
      setHtml(title, choice ? reviewTitleHtml(choice) + consequences.join('')
        : '<h3>' + esc(request?.gone ? T.choiceGone : T.reviewNoChoices) + '</h3>');
      const signatures = [choice, request, canInspect, chosen, last.checkpointLabels, preview.sides, preview.plan?.sources];
      const signature = JSON.stringify(signatures);
      if (host.__opSignature !== signature) {
        host.__opSignature = signature;
        if (!choice) {
          host.replaceChildren();
        } else if (last.previewDirty || last.resolvingAnswers) {
          host.textContent = T.reviewEvidenceWaiting;
        } else if (request.error) {
          host.innerHTML = '<p class="error-line">' + esc(request.error) + '</p><button class="secondary" data-retry-review>' +
            esc(T.reviewEvidenceRetry) + '</button>';
        } else if (request.loading) {
          host.textContent = T.reviewEvidenceLoading;
        } else if (request.sides?.length && window.OPSharingReview) {
          window.OPSharingReview.render(host, { choice, sides: request.sides, selected: chosen, sideName: sideText,
            sources: preview.plan?.sources || [], assessment: preview.plan?.assessments?.[choice.unit.id], canInspect });
        } else {
          host.textContent = T.reviewEvidenceUnavailable;
        }
      }
      for (const button of el('heldPreview').querySelectorAll('[data-inspect-choice], [data-inspect-ref]')) {
        button.disabled = !canInspect;
      }
      renderDecision(choice, chosen);
      const next = consecutiveChoice(choice);
      el('reviewNext').hidden = !next || (choice && chosen == null);
      el('reviewNext').__opNext = next;
    }
    /** Where the answered row stands in the review's scrolling choice list. */
    function anchoredChoice() {
      if (!anchor) { return null; }
      const list = el('choices');
      const node = Array.from(list.children).find((item) => item.dataset.choiceId === anchor.id);
      if (!node) { return null; }
      const row = node.getBoundingClientRect();
      const nav = list.closest('.sh-review-nav');
      if (window.getComputedStyle(list).display === 'flex') {
        return { viewport: list, axis: 'scrollLeft', position: row.left - list.getBoundingClientRect().left };
      }
      if (nav.scrollHeight > nav.clientHeight) {
        return { viewport: nav, axis: 'scrollTop', position: row.top - nav.getBoundingClientRect().top };
      }
      return { position: row.top };
    }
    /** The already-covered answer to an ordinary Pull: nothing new to offer,
     *  and the Revisit that offers the checkpoint's material again. */
    function renderCovered() {
      const covered = last.preview ? null : last.covered;
      el('coveredAnswer').hidden = !covered;
      if (!covered) { return; }
      el('coveredTitle').textContent = fill(T.previewTitle, { operation: operation('pull'), checkpoint: checkpointText(covered.checkpoint_id) });
      el('revisitCovered').disabled = !!last.busy;
      el('discardCovered').disabled = !!last.busy;
    }
    function renderPreview() {
      const preview = last.preview;
      const outcome = (last.outcomes || {}).preview;
      el('previewZone').hidden = !preview && !last.covered && !outcome;
      el('heldPreview').hidden = !preview;
      el('previewSummary').hidden = !preview;
      renderCovered();
      // A refreshed preview carries the refusal's sentence as its notice; it is
      // said once, with the preview it explains.
      renderOutcome('preview', preview && preview.notice);
      if (!preview) {
        el('choices').innerHTML = '';
        anchor = null;
        setHtml(el('conflicts'), '');
        el('policyControl').innerHTML = '';
        el('policyControl').__opSignature = undefined;
        setHtml(el('previewBasics'), '');
        setHtml(el('previewFacts'), '');
        setHtml(el('databaseWarning'), '');
        setHtml(el('agentsWarning'), '');
        return;
      }
      const checkpoint = (last.checkpoints || []).find((row) => row.checkpoint_id === preview.checkpoint_id);
      const op = preview.revisit ? T.revisit : operation(preview.operation);
      el('previewOperation').textContent = op;
      setHtml(el('previewGlyph'), window.OPSharing.operationGlyph(preview.operation === 'pull' ? 'pull' : 'move'));
      el('previewTitle').textContent = checkpoint?.note?.label || ((last.checkpointLabels || {})[preview.checkpoint_id]) || 'Checkpoint ' + short(preview.checkpoint_id);
      el('previewTitle').title = preview.checkpoint_id;
      el('previewByline').textContent = [checkpoint?.collaborator_name, checkpoint?.created_at ? window.OPSharing.relativeDate(checkpoint.created_at) : ''].filter(Boolean).join(' · ');
      el('previewByline').title = checkpoint?.created_at ? new Date(checkpoint.created_at).toLocaleString() : '';
      el('previewNotice').hidden = !preview.notice;
      el('previewNotice').textContent = preview.notice || '';
      setHtml(el('databaseWarning'), databaseHtml(preview));
      setHtml(el('agentsWarning'), agentsHtml(preview));
      setHtml(el('previewBasics'), basicsHtml(preview));
      setPlanHtml(el('previewFacts'), factsHtml(preview));
      setPlanHtml(el('reviewPlanChanges'), changesHtml(preview));
      const stale = !!last.previewDirty || !!last.resolvingAnswers;
      el('previewFacts').hidden = stale;
      el('reviewPlanChanges').hidden = stale;
      setHtml(el('reviewCarried'), preview.carried?.length
        ? line(T.carried, preview.carried.map((ref) => refButton(ref)).join(', ')) : '');
      el('previewUpdating').hidden = !last.previewDirty;
      el('previewUpdatingText').textContent = last.resolvingAnswers
        ? last.progressLine || T.updatingPreview
        : T.previewNeedsUpdating;
      el('resolveAnswers').hidden = !!last.resolvingAnswers;
      const open = last.open || [];
      el('reviewReady').textContent = stale ? '' : open.length ? fill(T.openCount, { count: open.length }) : T.reviewReady;
      renderPolicyControl(preview);
      // A Pull that is not yet a Revisit offers to become one.
      el('revisitControl').hidden = preview.operation !== 'pull' || !!preview.revisit;
      el('revisitPreview').disabled = !!last.busy || !!last.resolvingAnswers;
      setHtml(el('conflicts'), stale ? '' : conflictsHtml(preview));
      renderChoices(preview);
      renderReviewEvidence(preview);
      el('applyPreview').textContent = T.apply + ' ' + op;
      const origin = (last.origins || []).find((row) => row.origin_id === preview.origin_id);
      el('applyPreview').disabled = !origin?.available || !!last.busy || stale || open.length > 0;
      el('discardPreview').disabled = !!last.busy;
      el('reviewBack').disabled = !!last.busy;
    }

    // ---- note ----
    /** The editor is filled once per opening, so what is being typed survives
     *  every other update; Save waits on a collaborator name. */
    let noteOpened = null;
    const noteForms = new Map();
    let noteFormKey = null;
    let savingNoteKey = null;
    function settleNote() {
      const busy = !!(last && last.busy);
      const resolving = !!(last && last.resolvingAnswers);
      el('saveNote').disabled = busy || resolving || !el('noteName').value.trim();
      el('cancelNote').disabled = busy;
    }
    function renderNote() {
      const editing = last.noteEditing;
      el('noteZone').hidden = !editing;
      renderOutcome('note');
      if (!editing) {
        if (savingNoteKey && savingNoteKey.startsWith(last.selected + ':')) noteForms.delete(savingNoteKey);
        savingNoteKey = null;
        noteFormKey = null;
        noteOpened = null;
        return;
      }
      if (!last.busy && (last.outcomes || {}).note?.errors?.length) savingNoteKey = null;
      if (noteOpened !== editing.opened) {
        noteOpened = editing.opened;
        noteFormKey = last.selected + ':' + editing.checkpoint_id;
        const saved = noteForms.get(noteFormKey);
        el('noteTitle').textContent = fill(T.noteHeading, { checkpoint: checkpointText(editing.checkpoint_id) });
        el('noteLabel').value = saved ? saved.label : (editing.label || '');
        setMessage(noteMessageField, 'noteMessage', saved ? saved.message : (editing.message || ''));
        el('noteName').value = saved ? saved.name : (last.collaboratorName || '');
      }
      settleNote();
    }
    for (const id of ['noteName', 'noteLabel', 'noteMessage']) {
      el(id).addEventListener('input', () => {
        if (noteFormKey) noteForms.set(noteFormKey, { name: el('noteName').value, label: el('noteLabel').value, message: el('noteMessage').value });
        settleNote();
      });
    }
    el('noteMessage').addEventListener('keydown', (event) => {
      if (event.key !== 'Escape') return;
      queueMicrotask(() => {
        if (noteFormKey) noteForms.set(noteFormKey, { name: el('noteName').value, label: el('noteLabel').value, message: el('noteMessage').value });
      });
    });
    el('saveNote').addEventListener('click', () => {
      if (!last || !last.noteEditing) { return; }
      savingNoteKey = noteFormKey;
      vscode.postMessage({
        type: 'save_note',
        checkpoint: last.noteEditing.checkpoint_id,
        collaboratorName: el('noteName').value,
        label: el('noteLabel').value,
        message: el('noteMessage').value,
      });
    });
    el('cancelNote').addEventListener('click', () => {
      if (noteFormKey) noteForms.delete(noteFormKey);
      vscode.postMessage({ type: 'cancel_note' });
    });
    el('resolveAnswers').addEventListener('click', () => vscode.postMessage({ type: 'resolve_answers' }));

    // ---- push ----
    let pushesSeen = null;
    const revealedPushSheets = new Set();
    let pushSheetKey = '';
    let pushSheetAttempt = '';
    function renderPush() {
      el('pushZone').hidden = !last.selected;
      const input = el('collaboratorName');
      if (formOrigin !== last.selected) {
        formOrigin = last.selected;
        const form = pushForms.get(formOrigin);
        const prepared = last.pushPreview;
        const preparedNote = last.pushNote || {};
        input.value = form ? form.name : (prepared?.manifest?.collaborator_name || last.collaboratorName || '');
        el('pushLabel').value = form ? form.label : (preparedNote.label || '');
        setMessage(pushMessageField, 'pushMessage', form ? form.message : (preparedNote.message || ''));
        hostName = last.collaboratorName;
      } else if (hostName !== last.collaboratorName) {
        hostName = last.collaboratorName;
        if (document.activeElement !== input) {
          input.value = last.collaboratorName || '';
          const form = pushForms.get(formOrigin);
          if (form) pushForms.set(formOrigin, { ...form, name: input.value });
        }
      }
      const origin = (last.origins || []).find((item) => item.origin_id === last.selected);
      el('pushPublisher').textContent = input.value ? 'as ' + input.value : 'Set your name';
      el('preparePush').textContent = origin ? 'Push to “' + origin.label + '”…' : T.preparePush;
      el('preparePush').disabled = !!last.busy || !!last.pushFenced || !origin || !origin.available;
      const pp = last.pushPreview;
      input.disabled = !!pp;
      const previewHost = el('pushPreview');
      el('pushForm').hidden = !!pp;
      previewHost.hidden = !pp;
      const scope = pp?.scope || [];
      const limitedScope = last.draft?.scope_ceiling?.some(key => !scope.includes(key));
      const key = pp ? JSON.stringify([pp, last.pushNote, last.pushAttempt, last.checkpointLabels, origin?.label, origin?.folder, limitedScope]) : '';
      const focused = previewHost.contains(document.activeElement) ? document.activeElement.id : '';
      const scroll = previewHost.scrollTop;
      const previousAttempt = pushSheetAttempt;
      if (key !== pushSheetKey) {
        pushSheetKey = key;
        pushSheetAttempt = pp?.attempt_id || '';
        previewHost.innerHTML = '';
      }
      if (pp && !previewHost.firstElementChild) {
        const summary = last.pushSummary || { parents: [], contributions: [], units: 0, files: 0, directories: 0 };
        const label = (last.pushNote || {}).label;
        const named = label ? fill(T.checkpointNamed, { label: label, id: short(pp.checkpoint_id) }) : short(pp.checkpoint_id);
        const pushLine = (label, value) => '<div class="sh-line"><span class="muted">' + esc(label) + '</span><span>' + value + '</span></div>';
        previewHost.insertAdjacentHTML('beforeend',
          '<strong id="pushSheetHeading" tabindex="-1" title="' + esc(pp.checkpoint_id) + '">' + window.OPSharing.operationGlyph('push') + esc(fill(T.pushPreviewTitle, { checkpoint: named })) + '</strong>' +
          pushLine('To', origin ? esc(origin.label + ' · ' + origin.folder) : '') +
          pushLine('Pushing as', esc(pp.manifest.collaborator_name)) +
          ((last.pushNote || {}).label ? pushLine('Title', '<span data-push-note="label">' + esc(last.pushNote.label) + '</span>') : '') +
          ((last.pushNote || {}).message ? pushLine('Message', '<span data-push-note="message">' + esc(last.pushNote.message) + '</span>') : '') +
          pushLine(T.scopeHeading, esc(scope.map(key => T.scopeKeys[key] || key).join(', ') || T.researchOnly)) +
          (pp.manifest.provenance || []).map((entry) => {
            const roles = [];
            if (entry.kind === 'full' && (entry.order === 0 || entry.adopted_scope !== undefined)) roles.push('Built on');
            if (entry.order > 0) roles.push((entry.considered_kind || entry.kind) === 'units' ? 'Carried from' : 'Considered');
            return pushLine(roles.join(' · ') || T.provenance, checkpointRef(entry.source) +
              ((entry.units || []).length ? ' (' + entry.units.length + ' ' + (entry.units.length === 1 ? 'unit' : 'units') + ')' : ''));
          }).join('') +
          pushLine('Contains', summary.units + ' ' + (summary.units === 1 ? 'unit' : 'units') + ' · ' + summary.files + ' ' + (summary.files === 1 ? 'file' : 'files') + ' · ' + summary.directories + ' ' + (summary.directories === 1 ? 'directory' : 'directories')) +
          '<p class="muted">' + esc(T.pushFolderAccess) +
          (limitedScope ? ' ' + esc(T.pushPartialScope) : '') +
          '</p><p>' + esc(T.pushPermanence) + '</p>');
        const actions = document.createElement('div');
        actions.className = 'zone-actions';
        const confirm = document.createElement('button');
        confirm.id = 'confirmPush';
        confirm.textContent = last.pushAttempt ? T.retryPush : 'Push checkpoint';
        confirm.disabled = !!last.busy || !!last.resolvingAnswers;
        confirm.addEventListener('click', () => vscode.postMessage({ type: 'push_confirm', attemptId: pp.attempt_id }));
        actions.appendChild(confirm);
        if (!last.pushAttempt) {
          const cancel = document.createElement('button');
          cancel.id = 'cancelPush';
          cancel.className = 'secondary';
          cancel.textContent = 'Cancel';
          cancel.addEventListener('click', () => vscode.postMessage({ type: 'cancel_push_preview' }));
          actions.appendChild(cancel);
        }
        previewHost.appendChild(actions);
        if (!last.pushAttempt && !revealedPushSheets.has(pp.attempt_id)) {
          revealedPushSheets.add(pp.attempt_id);
          const reveal = () => {
            if (last?.pushPreview?.attempt_id !== pp.attempt_id) return;
            el('pushSheetHeading')?.focus({ preventScroll:true });
          };
          if (window.requestAnimationFrame) window.requestAnimationFrame(reveal); else reveal();
        }
      }
      if (focused && previousAttempt === pp?.attempt_id && el(focused) && document.activeElement !== el(focused)) {
        el(focused).focus({ preventScroll:true });
        previewHost.scrollTop = scroll;
      }
      const confirm = el('confirmPush');
      if (confirm) confirm.disabled = !!last.busy || !!last.resolvingAnswers;
      const attempt = last.pushAttempt;
      el('pushAttempt').hidden = !attempt;
      el('pushAttempt').innerHTML = attempt
        ? '<span class="muted">' + esc(T.attempt) + '</span> <code>' + esc(attempt.attempt_id) + '</code> ' +
          '<span class="muted">' + esc(T.state) + '</span> <span data-attempt-state>' + esc(attempt.state) + '</span>' +
          (attempt.detail ? ' · ' + esc(attempt.detail) : '') +
          (!pp && attempt.state !== 'abandoned' ? ' <button class="secondary" data-retry-push="' + esc(attempt.attempt_id) + '">' + esc(T.retryPush) + '</button>' : '')
        : '';
      renderOutcome('push');
      if (pushesSeen !== null && last.pushesLanded !== pushesSeen) {
        // Clear the form that was published, even if another origin is shown.
        const landed = last.lastPushedOrigin;
        const saved = pushForms.get(landed);
        if (saved) pushForms.set(landed, { ...saved, label: '', message: '' });
        if (formOrigin === landed) {
          el('pushLabel').value = '';
          setMessage(pushMessageField, 'pushMessage', '');
        }
      }
      pushesSeen = last.pushesLanded;
      const pushed = last.outcomes && last.outcomes.push && last.outcomes.push.notice ? last.pushed : null;
      el('pushResult').hidden = !pushed;
      el('pushResult').innerHTML = pushed
        ? line(T.state, esc(pushed.state)) +
          line(T.folder, esc(pushed.folder)) +
          line(T.transport, esc(pushed.transport == null ? T.notReported : pushed.transport)) +
          '<p class="muted">Delivery to other machines is unknown.</p>'
        : '';
    }

    function renderAttempts() {
      el('persistentAttempts').innerHTML = (last.attemptsError ? '<div class="error-line">' + esc(last.attemptsError) + '</div>' : '') +
        (last.attempts || []).filter(attempt => attempt.attempt_id !== last.pushAttempt?.attempt_id).map(attempt =>
          '<div class="warnings"><strong>' + esc(T.unfinishedPush) + '</strong> ' + checkpointRef(attempt.checkpoint_id) + ' · ' + esc(attempt.state) +
          (attempt.detail ? '<div>' + esc(attempt.detail) + '</div>' : '') +
          '<button class="secondary" data-retry-push="' + esc(attempt.attempt_id) + '"' + (last.busy ? ' disabled' : '') + '>' + esc(T.retryPush) + '</button></div>').join('');
    }
    /** The toolbar's own outcome: the banner carries nothing a zone below produced. */
    function renderTop() {
      const outcome = (last.outcomes || {}).top;
      const errors = (outcome && outcome.errors) || [];
      el('errorLine').hidden = !errors.length;
      el('errorLine').innerHTML = errors.map((message) => '<div>' + esc(message) + '</div>').join('');
      const notice = (outcome && outcome.notice) || '';
      el('noticeLine').hidden = !notice;
      el('noticeLine').textContent = notice;
      const warnings = (outcome && outcome.warnings) || [];
      el('warnings').hidden = !warnings.length;
      el('warningList').innerHTML = warnings.map((message) => '<li>' + esc(message) + '</li>').join('');
      const running = last.busy && last.running && last.running.zone === 'top';
      el('busyLine').hidden = !running;
      el('busyLine').textContent = running ? (last.progressLine || T.working) : T.working;
    }
    let resultKey = '';
    function render() {
      // The choice answered last stays where it stands whatever this render
      // brings or takes above it: each render scrolls back what it moved the
      // choice by, so a scroll the user makes meanwhile stands.
      const anchoredBefore = anchoredChoice();
      el('btnAddShareFolder').disabled = !!last.busy || !!last.resolvingAnswers;
      el('firstRunAdd').disabled = !!last.busy || !!last.resolvingAnswers;
      renderTop();
      renderOrigins();
      renderDraft();
      renderPush();
      renderNote();
      renderPreview();
      const reviewOpen = !!(last.preview || last.covered);
      el('sharingHome').hidden = !last.selected || reviewOpen || !!last.diff;
      home.update(last);
      el('diffZone').hidden = !last.diff || reviewOpen;
      diffView.update(last);
      const reading = !!(reviewOpen || last.diff);
      if (focusedReading && !reading) navigationOpener?.()?.focus({ preventScroll: true });
      focusedReading = reading;
      renderAttempts();
      renderProgress();
      for (const button of document.querySelectorAll('#origins [data-act="rebind"], #origins [data-act="detach"], [data-retry-push]')) {
        button.disabled = !!last.busy || !!last.resolvingAnswers;
      }
      const selectedOrigin = (last.origins || []).find((item) => item.origin_id === last.selected);
      el('preparePush').disabled = !!last.busy || !!last.resolvingAnswers || !!last.pushFenced || !selectedOrigin || !selectedOrigin.available;
      const key = last.preview ? [last.preview.operation, last.preview.checkpoint_id, last.preview.revisit].join(':') : last.covered ? 'covered:' + last.covered.checkpoint_id : '';
      if (anchor) {
        const anchoredAfter = anchoredChoice();
        const moved = anchoredBefore && anchoredAfter && anchoredBefore.viewport === anchoredAfter.viewport
          ? anchoredAfter.position - anchoredBefore.position : 0;
        if (moved && anchoredAfter.viewport) { anchoredAfter.viewport[anchoredAfter.axis] += moved; }
        else if (moved) { window.scrollBy?.(0, moved); }
        if (!last.previewDirty && !last.resolvingAnswers) { anchor = null; }
      }
      if (key && key !== resultKey) {
        // A new preview opens with its summary collapsed.
        el('previewSummary').open = false;
        openSections.delete('writes');
        openSections.delete('deletions');
        for (const more of el('reviewPlanChanges').querySelectorAll('details[data-plan-more]')) {
          more.open = false;
        }
        el('previewZone').scrollIntoView?.({ block: 'start' });
        el('previewZone').focus({ preventScroll: true });
      }
      resultKey = key;
      revealOutcomes();
      if (focusReturnsSeen !== null && last.focusReturn !== focusReturnsSeen) { returnFocus(); }
      focusReturnsSeen = last.focusReturn;
      rendered = true;
    }

    window.addEventListener('message', (event) => {
      const msg = event.data;
      if (msg?.type === 'inspection_action') {
        const opener = pendingOpeners.get(msg.token);
        if (!opener) return;
        pendingOpeners.delete(msg.token);
        if (msg.accepted) {
          inspectionOpener = opener.find;
          for (const [token, older] of pendingOpeners) {
            if (older.serial < opener.serial) pendingOpeners.delete(token);
          }
        }
        return;
      }
      if (msg?.type === 'state') {
        last = msg;
        render();
      }
    });
    vscode.postMessage({ type: 'ready' });
  </script>
</body>
</html>`;
  }
}
