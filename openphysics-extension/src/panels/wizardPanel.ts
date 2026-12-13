import * as vscode from "vscode";

import { HUMANIZE_LABEL_SCRIPT } from "../labels";
import {
  BackendClient,
  BackendHttpError,
  INIT_REQUEST_BACKSTOP_TIMEOUT_MS,
} from "../backendClient";
import type { HostStateMutationDependencies } from "../extensionCore";
import {
  BUILD_UPON_EXPLANATION,
  listRowClientScript,
  listRowStyles,
  removeImportConfirmation,
} from "../listRowView";
import {
  BuildPolicy,
  CodexHooksState,
  InitializeResponse,
  InitProgress,
  LiteratureImportOutcome,
  ProjectGuidanceEntry,
  ProjectGuidanceSave,
  targetErrorText,
  TargetDeleteRemovals,
  TargetEnvelope,
  TargetRow,
  TranscriptImportOutcome,
  CapabilityReport,
  ExtensionSnapshot,
  WizardDraft,
  WizardStatePayload,
  WizardValidationIssue,
} from "../types";
import { randomUUID } from "node:crypto";
import {
  GUIDANCE_ACTION_FAILED,
  GUIDANCE_SAVE_TEXT,
  GuidanceEntryNotHeld,
  GuidanceFieldError,
  GuidanceNotSaved,
  GuidanceSaves,
} from "../guidanceSaves";
import { OnboardItem, ProviderCapabilitiesResponse } from "../types";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import { baseStyles, escapeHtml, nonce, webviewDistRoot, webviewVendorRoot } from "./shared";
import {
  isSmartFieldSaveRequest,
  smartFieldError,
  smartFieldKatexAssets,
  smartFieldSaved,
  smartFieldScriptUri,
  smartFieldStyles,
} from "./smartField";
import { PROVIDER_MEMBERS, TARGET_TYPE_MEMBERS } from "../generated/vocab";
import {
  coerceTargetFieldValue,
  parseStageFieldId,
  parseTargetFieldId,
  splitStageRows,
  TARGET_FIELD_SPECS,
  targetEditorStyles,
  validateTargetReady,
} from "./targetEditor";
import { guidanceEditorStyles, parseGuidanceFieldId } from "./guidanceEditor";

/** The Step-2 project fields, keyed `wizard:<field>` by their smart-field mounts.
 *  Both are config leaves at config root, so the field name is the config path. */
const WIZARD_CONFIG_FIELDS = ["research_question", "conventions"] as const;

// These capabilities require an explicit opt-in through project configuration.
const WIZARD_EXCLUDED_CAPABILITY_IDS = new Set(["cartography"]);

export function parseWizardFieldId(fieldId: string): string | null {
  const parts = String(fieldId).split(":");
  if (parts[0] !== "wizard" || parts.length !== 2) {
    return null;
  }
  return (WIZARD_CONFIG_FIELDS as readonly string[]).includes(parts[1]) ? parts[1] : null;
}

/** Pull the Step-2 project fields out of a `/settings/resolved` payload.
 *  `conventions` is stored as a list and edited as a newline-joined textarea. */
export function projectFieldsFromSettings(
  settings: Record<string, unknown>
): { research_question?: string; conventions?: string } {
  const effective = (settings.effective ?? {}) as Record<string, unknown>;
  const out: { research_question?: string; conventions?: string } = {};
  if (typeof effective.research_question === "string") {
    out.research_question = effective.research_question;
  }
  if (Array.isArray(effective.conventions)) {
    out.conventions = (effective.conventions as unknown[]).map(String).join("\n");
  }
  return out;
}

/**
 * Extract only explicit effective capability enables.  Missing/malformed
 * entries intentionally fall back to the host report's persisted value, while
 * a resolved boolean remains authoritative during a host refresh.
 */
export function capabilityEnabledFromSettings(settings: Record<string, unknown>): Record<string, boolean> {
  const effective = (settings.effective ?? {}) as Record<string, unknown>;
  const raw = effective.capabilities;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return {};
  }
  const enabled: Record<string, boolean> = {};
  for (const [id, value] of Object.entries(raw as Record<string, unknown>)) {
    if (typeof value === "boolean") {
      enabled[id] = value;
      continue;
    }
    if (!value || typeof value !== "object" || Array.isArray(value)) {
      continue;
    }
    const candidate = (value as Record<string, unknown>).enabled;
    if (typeof candidate === "boolean") {
      enabled[id] = candidate;
    }
  }
  return enabled;
}

/** The Codex setup action that writes the OpenPhysics hook entries into the
 *  Codex config, spelled as the daemon API contract advertises it. Idempotent,
 *  and it creates `~/.codex/config.toml` where Codex has never been launched. */
const CODEX_HOOKS_SETUP_ACTION = "codex.fix_mcp_routing";

/** Whether a daemon refusal is "this project does not exist yet".
 *
 *  Every call the hook flow makes — the wizard-state read, the setup action, the
 *  `serial_dispatch` patch — is absent from the daemon's pre-init allowlist, so
 *  each answers 409 until `POST /project/initialize` has run. The flow runs on
 *  Step 2, after that call, so this is a backstop against a project that goes
 *  away underneath the panel rather than a state the wizard walks through. The
 *  daemon maps only `ProjectNotInitializedError` to that status; every other
 *  refusal on these routes is a 400. */
function isProjectNotInitialized(error: unknown): boolean {
  return error instanceof BackendHttpError && error.status === 409;
}

/** How often the panel reads the daemon's progress snapshots — the init one
 *  while an initialization is open, the import one while an import runs. */
const INIT_POLL_INTERVAL_MS = 1000;
/** Consecutive failed progress reads that end a recovery. Below this a poll
 *  failure is a skipped tick — the daemon is busy copying, not gone. */
const INIT_POLL_FAILURE_LIMIT = 5;

const INSTALL_STATE_MESSAGE =
  `OpenPhysics isn't fully installed yet. Run "OpenPhysics: Install or ` +
  `Update" from the Command Palette, then initialize again.`;
const ENGINE_STOPPED_MESSAGE =
  "The OpenPhysics engine stopped before the project finished initializing. " +
  "Check the OpenPhysics output channel for details, then press Initialize " +
  "Project to try again — initialization resumes safely.";

function engineErrorMessage(detail: string): string {
  return (
    `The OpenPhysics engine reported an error during initialization: ${detail}. ` +
    "Press Initialize Project to retry — it resumes safely."
  );
}

function step2TransportMessage(detail: string): string {
  return (
    `The engine didn't respond while finishing setup: ${detail}. ` +
    "Your settings are already saved; press Finish Setup to retry."
  );
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * What one row's import came to. The manifest row the item became, keyed the
 * way the list keys it — or the reason it did not land, as the row's error.
 * A link that failed or was unsupported did land: the daemon keeps a manifest
 * row carrying the verdict, so the list shows it there with its reason.
 */
export function importLanding(
  row: { key: string; kind: "file" | "link" },
  outcome: LiteratureImportOutcome,
): { kind: "document" | "transcript"; key: string } | string {
  if (row.kind === "file") {
    const skipped = (outcome.skipped ?? []).find((item) => item.path === row.key);
    if (skipped) {
      return skipped.error || "could not be copied";
    }
    const copied = outcome.files?.[0];
    return copied ? { kind: "document", key: copied.path } : "could not be copied";
  }
  const transcript = (outcome.transcripts ?? []).find(
    (item) => item.input_url === row.key || item.share_url === row.key,
  ) ?? outcome.transcripts?.[0];
  if (!transcript) {
    return "could not be imported";
  }
  if (transcript.status === "duplicate") {
    return transcript.error || "This conversation is already imported.";
  }
  return { kind: "transcript", key: transcript.share_url };
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    // A pending progress tick is never a reason to hold the host process open.
    (timer as unknown as { unref?: () => void }).unref?.();
  });
}

/** What the gate assumes when the daemon serves no hook block: nothing
 *  registered. Both of that branch's buttons are live, so a wizard that cannot
 *  read the real state still has a way forward. */
const CODEX_HOOKS_UNKNOWN: CodexHooksState = {
  registered: false,
  approved: 0,
  total: 0,
  verdict: "unknown",
  sequential_active: false,
};

/** A non-negative whole count, or 0. Guards the gate against a malformed pair:
 *  `approved === total` must not pass on two NaNs. */
function hookCount(value: unknown): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0 ? Math.floor(parsed) : 0;
}

/** Pull the Codex hook block out of a `GET /project/wizard-state` payload.
 *  The daemon serves it only while the provider is codex, so its absence is
 *  ordinary and reads as `null`. */
export function codexHooksFromWizardState(
  state: WizardStatePayload | null | undefined
): CodexHooksState | null {
  const raw = state?.codex_hooks as unknown;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return null;
  }
  const hooks = raw as Record<string, unknown>;
  const verdict = hooks.verdict;
  return {
    registered: hooks.registered === true,
    approved: hookCount(hooks.approved),
    total: hookCount(hooks.total),
    verdict: verdict === "trusted" || verdict === "untrusted" ? verdict : "unknown",
    sequential_active: hooks.sequential_active === true,
  };
}
import { deleteConfirmationMessage, dependentLabels } from "../dashboardModel";
import {
  ASSISTANT_ORCHESTRATOR_DEFAULT,
  ASSISTANT_ORCHESTRATOR_LABELS,
  ASSISTANT_ORCHESTRATOR_MEMBERS,
  PROVIDER_LABELS,
  TARGET_STATE_HOVERS,
  TARGET_TYPE_HOVERS,
  optionTags,
  skillCommandPrefix,
} from "../vocabLabels";

export interface WizardPanelDeps {
  /** The extension context — the wizard loads KaTeX from `dist/webview-vendor/` for
   *  its TeX-rendering smart-fields, which needs `extensionUri` + a webview asset root. */
  context: vscode.ExtensionContext;
  /**
   * Resolves the current daemon client per request. The wizard must not
   * cache a client: the daemon can restart (idle reap, crash, manual
   * restart, lock takeover) and rebind to a new ephemeral port mid-session,
   * so a captured reference goes stale. Every request resolves the live
   * client through the same provider the rest of the extension uses
   * (``getClient``), which the connection watchdog keeps current.
   */
  clientProvider: () => Promise<BackendClient | undefined>;
  workspaceRoot: string | undefined;
  appendLine: (line: string) => void;
  /**
   * Shell-owned slow host state.  This remains optional only while the shell is
   * being assembled; the neutral default below never falls back to a direct
   * readiness/capabilities request from the Wizard.
   */
  hostDependencies?: HostStateMutationDependencies;
  /** Fired after Step 1 commit (POST /project/initialize succeeds). */
  onInitialized?: () => Promise<void> | void;
  /** Fired after Step 2 commit (POST /project/wizard-step2/commit succeeds). */
  onCompleted?: () => Promise<void> | void;
  /** Cadence of the init and import progress polls. Overridden by tests that
   *  drive the whole state machine and have no reason to wait out real
   *  seconds. */
  initPollIntervalMs?: number;
  /** The daemon's last `GET /provider/capabilities` answer, whose served skill
   *  prefix the guide commands use when it is for the drafted provider. */
  providerCapabilities?: () => ProviderCapabilitiesResponse | undefined;
}

/** A page-2 import the host has in flight, ahead of the manifest row it
 *  becomes. `key` is the source path, or the share link as pasted. */
interface PendingImport {
  key: string;
  kind: "file" | "link";
  build_policy: BuildPolicy;
  status: "queued" | "importing" | "error";
  error?: string;
  done?: number;
  total?: number;
}

/** What the page-2 import zone renders: the two manifests as the daemon holds
 *  them, plus the rows still in flight. `landed` names a row that just arrived,
 *  for the one-shot flash. */
interface WizardImportsPayload {
  files: OnboardItem[];
  transcripts: TranscriptImportOutcome[];
  pending: PendingImport[];
  landed?: { kind: "document" | "transcript"; key: string };
}

type WizardHostState = ExtensionSnapshot["host"];

/** The daemon's `skills` readiness message while its compose seam holds a pass.
 *
 * Matched exactly rather than by substring, and pinned against the backend's
 * own copy by `tests/contract/provider-readiness/test_readiness_recomposing_message.py`,
 * so a reworded row cannot silently stop the wizard reporting the refresh. */
const SKILLS_RECOMPOSING_MESSAGE =
  "Skills are being recomposed for this project; agent files refresh in a moment.";

/** Whether the daemon says this project's skills are being recomposed.
 *
 * Derived from the readiness envelope's `skills` row, which the daemon reports
 * as a warning while its compose seam has a pass pending or running. The host
 * capability report is a separate subsystem and is not consulted: the wizard
 * only borrows its status line to say so.
 */
function skillsRecomposing(readiness: WizardHostState["readiness"]): boolean {
  const row = readiness?.checks?.find((check) => check.id === "skills");
  return row?.status === "warning" && row.message === SKILLS_RECOMPOSING_MESSAGE;
}

interface WizardCapabilityRow {
  id: string;
  label: string;
  enabled: boolean;
  available: boolean;
  reason: string;
  description: string;
}

const EMPTY_HOST_STATE: WizardHostState = {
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

/**
 * The no-host adapter is deliberately inert.  It lets the panel compile and
 * render fast Step-2 data before central fanout is wired, without reviving a
 * panel-owned slow endpoint call.
 */
const NO_HOST_DEPENDENCIES: HostStateMutationDependencies = {
  hostStateProvider: () => EMPTY_HOST_STATE,
  ensureHostState: async () => undefined,
  rescanHostState: async () => undefined,
  invalidateHostState: () => undefined,
  scheduleHostState: () => undefined,
};

/** The Step-2 target card, mapped from a daemon `TargetRow` to the field set the
 *  editor renders (the same fields the dashboard board edits). */
interface WizardTargetCard {
  id: string;
  label: string;
  type: string;
  state: string;
  deliverables: string[];
  suggestedStages: string[];
  /** The stored `suggested_stages` field as independently editable Stages. */
  stageRows: string[];
  suggestedNodes: string[];
  suggestedArtifacts: string[];
  oneOffInstructions: string[];
  makePlan: boolean;
  dependencyLabels: string[];
  /** The last write this card refused, or null. Travels on the model so every
   *  render reproduces it from state rather than a writer racing the repaint. */
  error: string | null;
}

interface WizardEntitiesPayload {
  targets: WizardTargetCard[];
  guidance: ProjectGuidanceEntry[];
  /** The guidance fields whose save was refused, each kept with its error. */
  guidanceErrors?: GuidanceFieldError[];
  nodeOptions: string[];
  targetOptions: { id: string; label: string }[];
}

interface WizardFastSettings {
  projectFields: { research_question?: string; conventions?: string };
  capabilityEnabled: Record<string, boolean>;
  provider?: string;
}

/**
 * Two-step bootstrap wizard panel.
 *
 * Step 1 collects deterministic preferences the Assistant cannot infer:
 * ``provider`` (which harness) and ``assistant_orchestrator`` (split / joint —
 * whether the Assistant and Orchestrator are staffed as two main threads or one).
 * Submitting Step 1 calls ``POST /project/initialize`` which creates
 * ``.openphysics/`` and runs the chosen provider's setup actions so the
 * MCP transport is ready.
 *
 * Step 2 collects project info (``research_question``, ``conventions``,
 * ``capabilities``) and the four project-level knob defaults, and carries the
 * import list: each file, folder, or chat share link the user adds is copied
 * into the project on the spot (``POST /literature/import``) and seeds its own
 * draft target, and a row's remove control is the only thing that deletes an
 * import — one confirmed item per click. **Every field writes live to
 * ``config.json``**: the user's typing autosaves through
 * ``POST /settings/patch``, and the Assistant writes the same paths through
 * ``setting.set_config`` over the post-init MCP transport. There is no draft —
 * what either party writes is the value, and a write to a knob the user has
 * already set stages for their approval instead of applying.
 *
 * Submitting Step 2 calls ``POST /project/wizard-step2/commit`` and shows
 * progress through any pending first initialization. The commit then flips
 * ``wizard_active`` false and runs the once-only bootstrap-complete setup.
 */
export class WizardPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsWizard";

  private draft: WizardDraft = {};
  private step: 1 | 2 = 1;
  /**
   * Fences all asynchronous view work.  A mode change or close invalidates the
   * epoch before an old request is allowed to post into a new Step-2 view.
   */
  private viewEpoch = 0;
  /** Latest request fences are per surface: a newer settings read must not
   * overwrite a still-current entity refresh, and vice versa. */
  private settingsRequestEpoch = 0;
  private entitiesRequestEpoch = 0;
  private hooksRequestEpoch = 0;
  /** The error of the last hook registration that threw, until one succeeds or
   *  Step 2 is arrived at again. Every hook reply carries it, so the page keeps
   *  offering the retry through checks, sequential-mode writes and a declined
   *  confirm, and a reply the request fence dropped is made good by the next. */
  private codexRegistrationError: string | null = null;
  /** Fast resolved settings are authoritative for persisted enable toggles. */
  private capabilityEnabled: Record<string, boolean> = {};
  /** The page-2 import list as the daemon holds it: the two manifests from
   *  the last `GET /literature/state` read — the rows the Literature panel
   *  shows, from the endpoint that serves them whether or not the literature
   *  capability is on. Re-read after every add and remove. */
  private imports: { files: OnboardItem[]; transcripts: TranscriptImportOutcome[] } = {
    files: [],
    transcripts: [],
  };
  /** Imports this panel has in flight, ahead of the manifest rows they
   *  become. The host owns these (only it can call showOpenDialog and the
   *  daemon); each runs as its own request, in order, so every row is its own
   *  progress bar. A row that failed stays until dismissed. */
  private pendingImports: PendingImport[] = [];
  /** The tail of the import queue: the next add chains on it. */
  private importQueue: Promise<void> = Promise.resolve();
  /** The id this panel stamped on its last `POST /project/initialize`. The
   *  daemon echoes it on the progress snapshot, which is how a recovered
   *  terminal outcome is known to belong to this submission and not to a
   *  second window's. */
  private initRequestId?: string;
  /** The Step-2 guidance editor's list and saves, as the Project Guidance panel
   *  keeps them (`guidanceSaves.ts`): a new entry is held here until it has
   *  content, and goes whole with every save until an answer lists it. */
  private readonly guidanceSaves = new GuidanceSaves();
  /** Per-target write refusals, by target id. The Step-2 editor renders these
   *  off the card model, so a refusal is a piece of host state the next render
   *  pulls — not something a writer has to push into the DOM after the repaint
   *  that would have wiped it. Set on a rejection, dropped on a success. */
  private readonly errorsByTargetId = new Map<string, string>();

  protected readonly options: WebviewPanelOptions;
  private readonly hostDependencies: HostStateMutationDependencies;

  constructor(private readonly deps: WizardPanelDeps) {
    super();
    this.hostDependencies = deps.hostDependencies ?? NO_HOST_DEPENDENCIES;
    this.options = {
      viewType: WizardPanel.viewType,
      title: "OpenPhysics: Initialize Project",
      viewColumn: vscode.ViewColumn.Active,
      retainContextWhenHidden: true,
      // KaTeX (for the TeX-rendering smart-fields) serves from dist/webview-vendor/;
      // the smart-field runtime bundle serves from dist/webview/.
      localResourceRoots: [webviewVendorRoot(deps.context), webviewDistRoot(deps.context)],
    };
  }

  async open(step?: 1 | 2): Promise<void> {
    // A caller resuming an interrupted setup passes step 2; a fresh init omits it
    // and keeps whatever step the instance already holds (1 for a new panel).
    if (!this.hasPanel) {
      this.viewEpoch += 1;
    }
    if (step !== undefined && step !== this.step) {
      this.setStep(step);
    }
    this.ensurePanel();
  }

  /**
   * Central shell fanout enters here after it has applied the coordinator's
   * guarded publication to ExtensionState.  The Wizard never owns a slow host
   * request; it only maps the shared value into Step-2 rows.
   */
  public publishHostState(host: WizardHostState, epoch = this.viewEpoch): void {
    if (!this.canPost(epoch, 2)) {
      return;
    }
    const payload = this.hostPayload(host);
    if (host.disconnected) {
      this.postForEpoch("host-disconnected", payload, epoch, 2);
    } else if (host.current) {
      this.postForEpoch("host-result", payload, epoch, 2);
    } else if (host.error) {
      this.postForEpoch("host-error", { ...payload, message: host.error }, epoch, 2);
    } else {
      this.postForEpoch("host-loading", payload, epoch, 2);
    }
  }

  protected onPanelDisposed(): void {
    // Keep a late coordinator/fast result from landing after close or reopen.
    this.viewEpoch += 1;
  }

  /** Keepalive: while the wizard is open, ping the live daemon below its idle
   *  timeout so a long Step-2 fill is never idle-reaped. ``clientProvider``
   *  re-resolves the current daemon each tick, so this survives an init
   *  rebind. The base clears the interval on dispose and re-attaches on reopen. */
  protected attachSubscriptions(): Array<() => void> {
    const KEEPALIVE_MS = 5 * 60 * 1000; // well under the daemon's 15-min idle reap
    const timer: ReturnType<typeof setInterval> = setInterval(() => {
      void this.deps
        .clientProvider()
        .then((client) => client?.health())
        .catch(() => {
          /* best-effort: the next tick retries */
        });
    }, KEEPALIVE_MS);
    return [() => clearInterval(timer)];
  }

  /** Resolve the live daemon client, or fail loudly if none is connected. */
  private async resolveClient(): Promise<BackendClient> {
    const client = await this.deps.clientProvider();
    if (!client) {
      throw new Error("The OpenPhysics engine is not connected.");
    }
    return client;
  }

  private setStep(step: 1 | 2): void {
    if (this.step !== step) {
      this.step = step;
      this.viewEpoch += 1;
    }
  }

  private canPost(epoch: number, step?: 1 | 2): boolean {
    return this.hasPanel && epoch === this.viewEpoch && (step === undefined || this.step === step);
  }

  /** Keep the check adjacent to the outbound post after each asynchronous hop. */
  private postForEpoch(
    type: string,
    payload: Record<string, unknown>,
    epoch: number,
    step?: 1 | 2,
  ): boolean {
    if (!this.canPost(epoch, step)) {
      return false;
    }
    this.post(type, payload);
    return true;
  }

  private beginSettingsRequest(): number {
    this.settingsRequestEpoch += 1;
    return this.settingsRequestEpoch;
  }

  private beginEntitiesRequest(): number {
    this.entitiesRequestEpoch += 1;
    return this.entitiesRequestEpoch;
  }

  private beginHooksRequest(): number {
    this.hooksRequestEpoch += 1;
    return this.hooksRequestEpoch;
  }

  private hostPayload(host: WizardHostState): Record<string, unknown> {
    const payload: Record<string, unknown> = {
      hostCurrent: host.current,
      hostLoading: host.loading,
      hostStale: host.stale,
      hostDisconnected: host.disconnected,
      hostEpoch: host.epoch,
      hostConnectionGeneration: host.connectionGeneration,
      skillsRecomposing: skillsRecomposing(host.readiness),
    };
    if (host.capabilities !== undefined) {
      payload.capabilities = this.capabilitiesFromHost(host.capabilities);
    }
    if (host.error !== undefined) {
      payload.message = host.error;
    }
    return payload;
  }

  private capabilitiesFromHost(reports: readonly CapabilityReport[]): WizardCapabilityRow[] {
    const visible = reports.filter(report => !WIZARD_EXCLUDED_CAPABILITY_IDS.has(report.capability_id));
    return visible.map((report) => ({
      id: report.capability_id,
      label: report.display_name,
      // A fresh resolved setting wins over a retained host report while the
      // next probe is pending.  Host availability remains display-only unless
      // the coordinator says it is current.
      enabled: this.capabilityEnabled[report.capability_id] ?? Boolean(report.enabled),
      available: report.available !== false,
      reason: report.unavailable_reason ?? "",
      description: report.description ?? "",
    }));
  }

  private async ensureHostState(epoch: number): Promise<void> {
    try {
      await this.hostDependencies.ensureHostState();
    } catch (error) {
      // The coordinator normally publishes the failure itself.  Logging here
      // prevents an optional adapter from becoming an unhandled rejection.
      this.deps.appendLine(
        `Wizard host-state ensure failed: ${error instanceof Error ? error.message : String(error)}`,
      );
      return;
    }
    if (this.canPost(epoch, 2)) {
      this.publishHostState(this.hostDependencies.hostStateProvider(), epoch);
    }
  }

  /**
   * A confirmed local mutation first dirties shared host state, then lets its
   * fast panel preparation settle, then schedules one replacement load.  The
   * final scheduling is deliberately independent of this panel's view epoch:
   * closing the editor may suppress a post, never required coordinator work.
   */
  private async invalidateHostAfterMutation(prepare: () => Promise<void>): Promise<void> {
    this.hostDependencies.invalidateHostState();
    try {
      await prepare();
    } finally {
      this.hostDependencies.scheduleHostState();
    }
  }

  protected async onReady(): Promise<void> {
    const epoch = this.viewEpoch;
    const step = this.step;
    const onStep2 = step === 2;
    if (onStep2) {
      // Reuse a current shared result immediately, then attach to its one
      // in-flight owner.  Neither operation waits before the fast Step-2 data
      // below is allowed to render.
      this.publishHostState(this.hostDependencies.hostStateProvider(), epoch);
      void this.ensureHostState(epoch);
    }

    const entitiesRequest = onStep2 ? this.beginEntitiesRequest() : undefined;
    const settingsRequest = onStep2 ? this.beginSettingsRequest() : undefined;
    const entities = onStep2
      ? this.fetchEntities(epoch, entitiesRequest)
      : Promise.resolve<WizardEntitiesPayload>({ targets: [], guidance: [], nodeOptions: [], targetOptions: [] });
    const fastSettings = onStep2
      ? this.fetchStep2Settings(epoch, settingsRequest)
      : Promise.resolve<WizardFastSettings | undefined>(undefined);
    const consent = onStep2 ? Promise.resolve(null) : this.fetchConsent();
    const importsRead = onStep2
      ? this.fetchImports()
      : Promise.resolve<WizardImportsPayload | undefined>(undefined);
    // Opening cold on Step 2 (a "finish setup" reopen): the Step-2 field values
    // live in config from the first keystroke, so they are read with the settings
    // rather than restored from a draft.
    const [resolvedEntities, resolvedConsent, resolvedSettings, resolvedImports] =
      await Promise.all([entities, consent, fastSettings, importsRead]);
    // The aggregate began both reads together, but either surface can be
    // superseded while its sibling is still pending.  Recheck adjacent to the
    // publication: a stale settings result must not rewrite the draft or ride
    // a later hydrate over the newer `project_fields` message (and likewise for
    // entities).
    const entitiesCurrent = !onStep2 || entitiesRequest === this.entitiesRequestEpoch;
    const settingsCurrent = !onStep2 || settingsRequest === this.settingsRequestEpoch;
    const currentEntities = entitiesCurrent ? resolvedEntities : undefined;
    const currentSettings = settingsCurrent ? resolvedSettings : undefined;
    if (
      currentSettings?.provider
      && !this.draft.provider
      && (PROVIDER_MEMBERS as readonly string[]).includes(currentSettings.provider)
    ) {
      this.draft = {
        ...this.draft,
        provider: currentSettings.provider as (typeof PROVIDER_MEMBERS)[number],
      };
    }
    this.postForEpoch("hydrate", {
      draft: this.draft,
      step,
      wizardCommand: this.wizardCommand(),
      newUserCommand: this.newUserCommand(),
      ...(currentEntities === undefined ? {} : { entities: currentEntities }),
      consent: resolvedConsent,
      ...(resolvedImports === undefined ? {} : { imports: resolvedImports }),
      ...(currentSettings === undefined ? {} : {
        projectFields: currentSettings.projectFields,
        capabilityEnabled: currentSettings.capabilityEnabled,
      }),
    }, epoch, step);
  }

  protected async handleMessage(message: any): Promise<void> {
    if (!message || typeof message.type !== "string") {
      return;
    }
    const epoch = this.viewEpoch;
    if (isSmartFieldSaveRequest(message)) {
      const stage = parseStageFieldId(message.fieldId);
      if (stage) {
        await this.handleStageTextSave(stage, message.value);
        return;
      }
      await this.handleSmartFieldSave(message);
      return;
    }
    switch (message.type) {
      case "set-capability":
        await this.setCapability(
          String(message.capabilityId ?? ""),
          Boolean(message.enabled)
        );
        return;
      case "codex-hooks-check":
        // The page's first read of an arrival on Step 2 says so: an arrival
        // starts the gate over, a registration's error with it.
        if (message.arrival === true) {
          this.codexRegistrationError = null;
        }
        await this.checkCodexHooks();
        return;
      case "codex-hooks-register":
        await this.registerCodexHooks();
        return;
      case "codex-hooks-sequential":
        await this.useSequentialMode();
        return;
      case "submit_step1":
        await this.submitStep1(message.draft, message.consent);
        return;
      case "submit_step2":
        await this.submitStep2();
        return;
      case "back":
        await this.goBackToStep1();
        return;
      case "pick_files":
        await this.pickFiles("files");
        return;
      case "pick_folder":
        await this.pickFiles("folder");
        return;
      case "add_share_link":
        this.addShareLink(String(message.url ?? ""));
        return;
      case "set_pending_policy": {
        // A stance flipped while the row waits its turn rides the import.
        const row = this.pendingImports.find(
          (item) => item.key === String(message.key ?? "") && item.status === "queued"
        );
        if (row) {
          row.build_policy = message.build_policy === "buildable" ? "buildable" : "do_not_build";
        }
        return;
      }
      case "dismiss_pending":
        this.pendingImports = this.pendingImports.filter(
          (item) => !(item.key === String(message.key ?? "") && item.status === "error")
        );
        this.postImports(epoch);
        return;
      case "set_import_policy":
        await this.setImportPolicy(
          message.kind === "transcript" ? "transcript" : "document",
          String(message.key ?? ""),
          message.build_policy === "buildable" ? "buildable" : "do_not_build",
        );
        return;
      case "remove_import":
        await this.removeImport(
          message.kind === "transcript" ? "transcript" : "document",
          String(message.key ?? ""),
          String(message.label ?? message.key ?? ""),
        );
        return;
      case "copy-text":
        await vscode.env.clipboard.writeText(String(message.text ?? ""));
        return;
      case "target-create":
        await this.createTarget();
        return;
      case "target-update":
        await this.updateTarget(message.targetId, message.payload);
        return;
      case "target-list-save": {
        const field = String(message.field || "");
        if (field !== "suggested_nodes" && field !== "dependencies" && field !== "suggested_artifacts") {
          return;
        }
        const values = Array.isArray(message.values)
          ? message.values.map((v: unknown) => String(v).trim()).filter(Boolean)
          : [];
        await this.updateTarget(message.targetId, { [field]: values });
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
        await this.updateTarget(targetId, { suggested_artifacts: merged }, epoch);
        return;
      }
      case "target-transition":
        await this.transitionTarget(message.targetId, message.toState);
        return;
      case "target-delete":
        await this.deleteTarget(message.targetId, message.label);
        return;
      case "guidance-add":
        await this.addGuidanceEntry();
        return;
      case "guidance-toggle":
        await this.toggleGuidance(message.id, message.enabled);
        return;
      case "guidance-delete":
        await this.deleteGuidance(message.id);
        return;
      case "guidance-move":
        await this.moveGuidance(message.id, message.dir);
        return;
      default:
        return;
    }
  }

  /** Host-side file/dir picker for the page-2 import zone. Every pick is
   *  its own import: the row appears at once and copies in turn. One dialog
   *  per kind: the native pickers on Linux and Windows cannot mix files and
   *  folders in a single dialog — a combined request degrades to a
   *  folder-style chooser where files are not selectable. */
  private async pickFiles(kind: "files" | "folder"): Promise<void> {
    const epoch = this.viewEpoch;
    const picked = await vscode.window.showOpenDialog({
      canSelectFiles: kind === "files",
      canSelectFolders: kind === "folder",
      canSelectMany: true,
      openLabel: "Add to project",
      title:
        kind === "files"
          ? "Select notes or files to bring into the project"
          : "Select folders to bring into the project",
      defaultUri: this.deps.workspaceRoot
        ? vscode.Uri.file(this.deps.workspaceRoot)
        : undefined,
    });
    if (!picked || !picked.length || !this.canPost(epoch, 2)) {
      return;
    }
    for (const uri of picked) {
      this.enqueueImport({ key: uri.fsPath, kind: "file" });
    }
  }

  /** A pasted share link imports on the spot: the daemon fetches it,
   *  normalizes it, and seeds its review target in one call. Its manifest row
   *  carries the verdict, so a link that failed shows up with its reason and
   *  can be retried by pasting it again. */
  private addShareLink(url: string): void {
    const trimmed = url.trim();
    if (!trimmed) {
      return;
    }
    this.enqueueImport({ key: trimmed, kind: "link" });
  }

  /** Add a row and chain its import behind whatever is already running. A
   *  key already pending is not added twice. */
  private enqueueImport(item: { key: string; kind: "file" | "link" }): void {
    if (this.pendingImports.some((row) => row.key === item.key)) {
      return;
    }
    const row: PendingImport = { ...item, build_policy: "do_not_build", status: "queued" };
    this.pendingImports = [...this.pendingImports, row];
    this.postImports();
    this.importQueue = this.importQueue.then(() => this.runImport(row));
  }

  /** Run one queued import to its outcome, drawing the copy as it lands.
   *
   *  An import is project content the user asked for, so it runs whether or
   *  not page 2 is still showing: Back, a reload of the view, or a closed
   *  panel change what the posts below can reach, never whether the copy
   *  happens. Each post takes the view as it stands at that moment. Only a
   *  dismissal, which removes the row, stops a queued import. */
  private async runImport(row: PendingImport): Promise<void> {
    if (!this.pendingImports.includes(row)) {
      return; // dismissed while it waited its turn
    }
    row.status = "importing";
    this.postImports();
    let client: BackendClient;
    try {
      client = await this.resolveClient();
    } catch (error) {
      row.status = "error";
      row.error = errorText(error);
      this.postImports();
      return;
    }
    const requestId = randomUUID();
    const polling = this.pollImportProgress(client, row, requestId);
    let outcome: LiteratureImportOutcome;
    try {
      outcome = await client.importLiteratureMaterial(
        row.kind === "file"
          ? {
              paths: [{ path: row.key, build_policy: row.build_policy }],
              client_request_id: requestId,
            }
          : {
              share_links: [{ url: row.key, build_policy: row.build_policy }],
              client_request_id: requestId,
            },
      );
    } catch (error) {
      polling.stop();
      row.status = "error";
      row.error = errorText(error);
      this.deps.appendLine(`Import failed for ${row.key}: ${row.error}`);
      this.postImports();
      return;
    }
    polling.stop();
    const landed = importLanding(row, outcome);
    if (typeof landed === "string") {
      row.status = "error";
      row.error = landed;
    } else {
      this.pendingImports = this.pendingImports.filter((item) => item !== row);
    }
    await this.fetchImports();
    this.postImports(this.viewEpoch, typeof landed === "string" ? undefined : landed);
    // The seed target is on the board now; the SSE refresh would show it too,
    // but not before the row it belongs to.
    await this.postEntities();
  }

  /** Follow the daemon's import snapshot for one row while its request is
   *  open. Only a snapshot stamped with this row's request id is ours. Each
   *  tick posts to the view as it stands, so a page the user left simply
   *  misses ticks and picks the fill up again when it is back. */
  private pollImportProgress(
    client: BackendClient,
    row: PendingImport,
    requestId: string,
  ): { stop(): void } {
    let stopped = false;
    const loop = async () => {
      while (!stopped) {
        await delay(this.initPollIntervalMs());
        if (stopped) {
          return;
        }
        let progress;
        try {
          progress = await client.importProgress();
        } catch {
          continue;
        }
        if (
          !progress?.active
          || progress.client_request_id !== requestId
          || typeof progress.done_items !== "number"
          || typeof progress.total_items !== "number"
        ) {
          continue;
        }
        row.done = progress.done_items;
        row.total = progress.total_items;
        this.postForEpoch("import_progress", {
          key: row.key,
          done: row.done,
          total: row.total,
        }, this.viewEpoch, 2);
      }
    };
    void loop();
    return { stop: () => { stopped = true; } };
  }

  /** Re-read the two manifests from the daemon into host state. A read that
   *  fails leaves the last lists standing, so the zone still renders — with
   *  its empty state on a cold open — rather than going blank. */
  private async fetchImports(): Promise<WizardImportsPayload> {
    try {
      const client = await this.resolveClient();
      const state = await client.getLiteratureState();
      this.imports = {
        files: state.files ?? [],
        transcripts: state.transcripts ?? [],
      };
    } catch (error) {
      this.deps.appendLine(`Import list read failed: ${errorText(error)}`);
    }
    return this.importsPayload();
  }

  private importsPayload(landed?: WizardImportsPayload["landed"]): WizardImportsPayload {
    return {
      files: this.imports.files,
      transcripts: this.imports.transcripts,
      pending: this.pendingImports.map((row) => ({ ...row })),
      ...(landed ? { landed } : {}),
    };
  }

  private postImports(epoch = this.viewEpoch, landed?: WizardImportsPayload["landed"]): void {
    this.postForEpoch("imports", { ...this.importsPayload(landed) }, epoch, 2);
  }

  /** Flip an imported row's build-upon stance. The switch flipped
   *  optimistically; a refused write re-reads the list, which restores it. */
  private async setImportPolicy(
    kind: "document" | "transcript",
    key: string,
    policy: BuildPolicy,
  ): Promise<void> {
    const epoch = this.viewEpoch;
    try {
      const client = await this.resolveClient();
      await client.setImportedMaterialPolicy(kind, key, policy);
      await this.fetchImports();
    } catch (error) {
      this.deps.appendLine(`Import stance update failed for ${key}: ${errorText(error)}`);
      await this.fetchImports();
      this.postImports(epoch);
    }
  }

  /** The one delete in the wizard: one named row, confirmed first. */
  private async removeImport(
    kind: "document" | "transcript",
    key: string,
    label: string,
  ): Promise<void> {
    const epoch = this.viewEpoch;
    if (!key) {
      return;
    }
    const confirm = await vscode.window.showWarningMessage(
      removeImportConfirmation(kind, label || key),
      { modal: true },
      "Remove"
    );
    if (confirm !== "Remove") {
      return;
    }
    try {
      const client = await this.resolveClient();
      await client.removeImportedMaterial(kind, key);
    } catch (error) {
      this.deps.appendLine(`Import removal failed for ${key}: ${errorText(error)}`);
    }
    await this.fetchImports();
    this.postImports(epoch);
    await this.postEntities({}, epoch);
  }

  /** Read the current (effective) integration-consent values and whether the
   *  consent zone still needs to be shown — it is skipped once a choice has been
   *  recorded with "don't ask again". Pre-init safe: the resolved-settings read
   *  is a pure cascade read (install-default -> user-global -> project). */
  private async fetchConsent(): Promise<{
    transcript_reading: boolean;
    auto_whitelist_tools: boolean;
    needed: boolean;
  }> {
    try {
      const client = await this.resolveClient();
      const resolved = (await client.getSettingsResolved()) as any;
      const integ = (resolved?.effective?.integration ?? {}) as any;
      return {
        transcript_reading: integ.transcript_reading !== false,
        auto_whitelist_tools: integ.auto_whitelist_tools !== false,
        needed: integ.suppress_consent_prompt !== true,
      };
    } catch {
      // Default to asking, with the behaviour-preserving values pre-checked.
      return { transcript_reading: true, auto_whitelist_tools: true, needed: true };
    }
  }

  // ---- Codex hook gate (Step 2, above the project form) ----------------------
  //
  // OpenPhysics needs its Codex hooks registered *and* approved to run with the
  // full feature set, and Codex approves hooks only in its own settings — the
  // daemon can write the entries but cannot approve them. Finish Setup therefore
  // waits until the hooks come back all-approved or the user accepts sequential
  // dispatch, the degraded mode that runs without them.
  //
  // The flow sits on Step 2 because that is where it can act: the wizard-state
  // read, the setup action and the `serial_dispatch` patch are all absent from
  // the daemon's pre-init allowlist (`_METHODS_WITHOUT_PROJECT`) and answer 409
  // until `POST /project/initialize` has run — which is Step 1's job.

  /** The Codex hook block from a fresh wizard-state read. */
  private async fetchCodexHooks(): Promise<CodexHooksState | null> {
    const client = await this.resolveClient();
    return codexHooksFromWizardState(await client.getWizardState());
  }

  /** Send the webview a hook snapshot, optionally with the error to show in the
   *  red box area, and the registration's error the panel holds. A reply
   *  always lands — the webview re-enables the button it locked on the way
   *  out. */
  private postCodexHooks(
    hooks: CodexHooksState | null,
    error: unknown = undefined,
    epoch = this.viewEpoch,
    request = this.hooksRequestEpoch,
  ): void {
    if (request !== this.hooksRequestEpoch) {
      return;
    }
    this.postForEpoch("codex_hooks", {
      hooks,
      error: error === undefined ? "" : errorText(error),
      registrationError: this.codexRegistrationError,
    }, epoch, 2);
  }

  /** Withdraw the gate — there is nothing for it to decide. Either the project
   *  serves no hook block (its provider is not codex), or the daemon says the
   *  project does not exist yet, which Step 2 should never see. */
  private postCodexHooksNotApplicable(
    epoch = this.viewEpoch,
    request = this.hooksRequestEpoch,
  ): void {
    if (request !== this.hooksRequestEpoch) {
      return;
    }
    this.postForEpoch("codex_hooks", {
      applicable: false,
      registrationError: this.codexRegistrationError,
    }, epoch, 2);
  }


  private async checkCodexHooks(
    epoch = this.viewEpoch,
    request = this.beginHooksRequest(),
  ): Promise<void> {
    try {
      const hooks = await this.fetchCodexHooks();
      if (!hooks) {
        this.postCodexHooksNotApplicable(epoch, request);
        return;
      }
      this.postCodexHooks(hooks, undefined, epoch, request);
    } catch (error) {
      if (isProjectNotInitialized(error)) {
        this.postCodexHooksNotApplicable(epoch, request);
        return;
      }
      this.logEntityError("codex hook check", error);
      this.postCodexHooks(null, error, epoch, request);
    }
  }

  /** Write the hook entries into the Codex config, then re-read. Registration
   *  alone does not approve them, so the reading normally lands on the "0 of N"
   *  branch — or straight on approved where Codex already trusts the entries.
   *  A registration that throws can have written the machine's hooks first
   *  (Codex's project entry refused after them), so it is followed by the same
   *  invalidation, read and schedule, and its error stands beside the reading
   *  until a registration succeeds or Step 2 is arrived at again. */
  private async registerCodexHooks(
    epoch = this.viewEpoch,
    request = this.beginHooksRequest(),
  ): Promise<void> {
    let failure: { error: unknown } | undefined;
    try {
      const client = await this.resolveClient();
      await client.runProviderSetupAction(CODEX_HOOKS_SETUP_ACTION);
    } catch (error) {
      if (isProjectNotInitialized(error)) {
        this.postCodexHooksNotApplicable(epoch, request);
        return;
      }
      // A config the daemon cannot merge is refused here; the message goes to
      // the red box beside whatever the hooks now read.
      this.logEntityError("codex hook registration", error);
      failure = { error };
    }
    // Set and cleared whichever request is current: the next reply carries it.
    this.codexRegistrationError = failure ? errorText(failure.error) : null;
    // Provider setup may alter host integration/readiness.  Invalidate before
    // the post-action hook refresh observes the newly configured provider.
    await this.invalidateHostAfterMutation(() =>
      failure
        ? this.recheckAfterFailedRegistration(failure.error, epoch, request)
        : this.checkCodexHooks(epoch, request)
    );
  }

  /** The read after a registration that threw: the fresh reading, posted with
   *  the registration's error beside it; where the read throws or serves no
   *  hook block, the registration's error with no reading. */
  private async recheckAfterFailedRegistration(
    registrationError: unknown,
    epoch: number,
    request: number,
  ): Promise<void> {
    let hooks: CodexHooksState | null = null;
    try {
      hooks = await this.fetchCodexHooks();
    } catch (error) {
      this.logEntityError("codex hook check", error);
    }
    if (hooks) {
      this.postCodexHooks(hooks, undefined, epoch, request);
    } else {
      this.postCodexHooks(null, registrationError, epoch, request);
    }
  }

  /** Accept the degraded mode, behind a modal confirm. */
  private async useSequentialMode(
    epoch = this.viewEpoch,
    request = this.beginHooksRequest(),
  ): Promise<void> {
    const confirm = await vscode.window.showWarningMessage(
      "Are you sure you want to use sequential mode? Some OpenPhysics features will not function in this mode.",
      { modal: true },
      "Use sequential mode"
    );
    if (confirm !== "Use sequential mode") {
      // Declined: nothing changes, but the reply still goes back so the button
      // the webview locked comes live again.
      if (request === this.hooksRequestEpoch) {
        this.postForEpoch("codex_hooks", { registrationError: this.codexRegistrationError }, epoch, 2);
      }
      return;
    }
    try {
      const client = await this.resolveClient();
      await client.patchSetting("integration.serial_dispatch", true, "project");
    } catch (error) {
      if (isProjectNotInitialized(error)) {
        this.postCodexHooksNotApplicable(epoch, request);
        return;
      }
      this.logEntityError("sequential mode", error);
      this.postCodexHooks(null, error, epoch, request);
      return;
    }
    // serial_dispatch is represented by readiness for the current provider.
    await this.invalidateHostAfterMutation(async () => {
      // The patch landed, so sequential dispatch is on whatever a re-read says;
      // the rest of the snapshot refreshes best-effort around that one fact.
      let hooks: CodexHooksState | null = null;
      try {
        hooks = await this.fetchCodexHooks();
      } catch (error) {
        this.logEntityError("codex hook check", error);
      }
      this.postCodexHooks(
        { ...(hooks ?? CODEX_HOOKS_UNKNOWN), sequential_active: true },
        undefined,
        epoch,
        request,
      );
    });
  }

  private async submitStep1(
    draft: WizardDraft,
    consent?: {
      transcript_reading: boolean;
      auto_whitelist_tools: boolean;
      dont_ask_again: boolean;
    } | null
  ): Promise<void> {
    const epoch = this.viewEpoch;
    this.draft = { ...this.draft, ...draft };
    const requestId = randomUUID();
    this.initRequestId = requestId;
    this.postForEpoch("step1_pending", {}, epoch, 1);

    let client: BackendClient;
    try {
      client = await this.resolveClient();
    } catch (error) {
      this.postUnavailableEngine(error, epoch);
      return;
    }

    // Attach first. An initialization already running on this daemon — ours,
    // left behind by an abandoned request, or another window's — is read out
    // rather than started a second time over the same project.
    const running = await this.readInitProgress(client);
    if (running?.active) {
      await this.readOutRunningInit(client, requestId, epoch, running);
      return;
    }

    const polling = this.pollInitProgress(client, epoch);
    let response: InitializeResponse;
    try {
      // Consent rides the init payload (applied at user-global scope inside init,
      // ahead of the provider setup action that honors auto-whitelist). It cannot
      // be written via a pre-init settings patch — the daemon rejects config
      // writes until the project DB exists.
      response = await client.initializeProject(
        {
          ...this.draft,
          ...(consent ? { consent } : {}),
          client_request_id: requestId,
        },
        { timeoutMs: INIT_REQUEST_BACKSTOP_TIMEOUT_MS },
      );
    } catch (error) {
      polling.stop();
      if (error instanceof BackendHttpError) {
        // The daemon answered, so the outcome is known and it is a refusal.
        this.postStep1Errors([engineErrorMessage(errorText(error))], epoch);
        return;
      }
      // The transport gave up over work the daemon may have completed. The
      // outcome is unknown here, not failed — go and read it.
      await this.readOutRunningInit(client, requestId, epoch);
      return;
    }
    polling.stop();
    if (response?.ok === false) {
      this.postForEpoch("step1_error", { errors: response.errors ?? [] }, epoch, 1);
      return;
    }
    await this.openStep2(epoch);
  }

  /**
   * Read out an initialization this panel will not receive a response for.
   *
   * The daemon holds a snapshot of the run in flight and retains the finished
   * run's outcome, so a request that was abandoned mid-flight — or one another
   * window owns — still has a real answer to read. Only when the answer cannot
   * be obtained does the init get reported as failed.
   */
  private async readOutRunningInit(
    client: BackendClient,
    requestId: string,
    epoch: number,
    seed?: InitProgress,
  ): Promise<void> {
    this.postForEpoch("step1_recovering", {}, epoch, 1);
    let health: { initialized?: boolean } | undefined;
    try {
      health = await client.health();
    } catch {
      health = undefined;
    }
    let progress = seed ?? (await this.readInitProgress(client));
    // What the daemon said about the run outranks whatever the health probe
    // did: the progress read came from the same daemon, and a run it reports as
    // active — or an outcome it has already recorded — is the stronger evidence.
    // Adopting an outcome makes its own daemon reads, and falls to the error
    // path below if the daemon really is gone.
    if (
      !progress?.active &&
      !progress?.outcome &&
      (!health || health.initialized !== true)
    ) {
      this.postStep1Errors([ENGINE_STOPPED_MESSAGE], epoch);
      return;
    }
    let failures = 0;
    while (progress?.active !== false) {
      await delay(this.initPollIntervalMs());
      if (!this.canPost(epoch, 1)) {
        return;
      }
      const next = await this.readInitProgress(client);
      if (!next) {
        failures += 1;
        if (failures >= INIT_POLL_FAILURE_LIMIT) {
          this.postStep1Errors([ENGINE_STOPPED_MESSAGE], epoch);
          return;
        }
        continue;
      }
      failures = 0;
      progress = next;
      if (next.active) {
        this.postInitProgress(next, epoch);
      }
    }
    if (progress.client_request_id === requestId && progress.outcome) {
      await this.openStep2(epoch);
      return;
    }
    await this.confirmUnattributedInit(client, epoch);
  }

  /**
   * Decide whether an init this panel cannot claim did its work anyway.
   *
   * The retained outcome carries another window's request id, or the daemon
   * restarted and dropped it. Initialization creates the project and nothing
   * else, so an initialized project on disk is the whole answer.
   */
  private async confirmUnattributedInit(
    client: BackendClient,
    epoch: number,
  ): Promise<void> {
    let health: { initialized?: boolean };
    try {
      health = await client.health();
    } catch {
      this.postStep1Errors([ENGINE_STOPPED_MESSAGE], epoch);
      return;
    }
    if (health?.initialized !== true) {
      this.postStep1Errors([ENGINE_STOPPED_MESSAGE], epoch);
      return;
    }
    await this.openStep2(epoch);
  }

  /** The Step-1 success continuation, shared by the response this panel
   *  received and an outcome it had to go and read. */
  private async openStep2(epoch: number): Promise<void> {
    try {
      // Initialization changes coordinator applicability from explicit pre-init
      // to initialized research.  Once the write succeeds, host state is dirty
      // even if the applicability was already initialized (a re-init may have
      // changed provider/readiness).  Lifecycle and fast data settle before one
      // replacement is scheduled; closing only suppresses webview publication.
      await this.invalidateHostAfterMutation(async () => {
        await this.deps.onInitialized?.();

        this.setStep(2);
        const step2Epoch = this.viewEpoch;
        this.publishHostState(this.hostDependencies.hostStateProvider(), step2Epoch);

        // Targets, guidance, and persisted project fields are fast Step-2
        // surfaces. They settle independently of the scheduled host reload.
        const entitiesRequest = this.beginEntitiesRequest();
        const settingsRequest = this.beginSettingsRequest();
        const [entities, settings, imports] = await Promise.all([
          this.fetchEntities(step2Epoch, entitiesRequest),
          this.fetchStep2Settings(step2Epoch, settingsRequest),
          this.fetchImports(),
        ]);
        const entitiesCurrent = entitiesRequest === this.entitiesRequestEpoch;
        const settingsCurrent = settingsRequest === this.settingsRequestEpoch;
        const currentEntities = entitiesCurrent ? entities : undefined;
        const currentSettings = settingsCurrent ? settings : undefined;
        this.postForEpoch("step2_open", {
          wizardCommand: this.wizardCommand(),
          newUserCommand: this.newUserCommand(),
          ...(currentEntities === undefined ? {} : { entities: currentEntities }),
          ...(currentSettings === undefined ? {} : {
            projectFields: currentSettings.projectFields,
            capabilityEnabled: currentSettings.capabilityEnabled,
          }),
          imports,
        }, step2Epoch, 2);
      });
    } catch (error) {
      this.postStep1Errors([engineErrorMessage(errorText(error))], epoch);
    }
  }

  private initPollIntervalMs(): number {
    return this.deps.initPollIntervalMs ?? INIT_POLL_INTERVAL_MS;
  }

  /** One progress read. A failed read is a skipped tick, never a verdict —
   *  the daemon is most likely busy inside the very work being polled for. */
  private async readInitProgress(
    client: BackendClient,
  ): Promise<InitProgress | undefined> {
    try {
      return await client.initializeProgress();
    } catch {
      return undefined;
    }
  }

  /** Render the daemon's staged progress while the init request is open. The
   *  loop ends on stop, on an epoch advance, and on panel close. */
  private pollInitProgress(
    client: BackendClient,
    epoch: number,
    step: 1 | 2 = 1,
    requestId?: string,
  ): { stop(): void } {
    let stopped = false;
    const run = async (): Promise<void> => {
      while (!stopped) {
        await delay(this.initPollIntervalMs());
        if (stopped || !this.canPost(epoch, step)) {
          return;
        }
        const progress = await this.readInitProgress(client);
        if (!stopped && progress?.active &&
            (requestId === undefined || progress.client_request_id === requestId)) {
          this.postInitProgress(progress, epoch, step);
        }
      }
    };
    void run();
    return { stop: () => { stopped = true; } };
  }

  private postInitProgress(progress: InitProgress, epoch: number, step: 1 | 2 = 1): void {
    this.postForEpoch(step === 1 ? "step1_progress" : "step2_progress", {
      stage: progress.stage ?? null,
      done: progress.done_items ?? null,
      total: progress.total_items ?? null,
    }, epoch, step);
  }

  /** Step-1 failure lines. The wire keeps the synthetic `_transport` field id;
   *  the webview renders it without a field prefix. `detail` is the underlying
   *  message, rendered smaller beneath. */
  private postStep1Errors(
    messages: string[],
    epoch: number,
    detail?: string,
  ): void {
    this.postForEpoch("step1_error", {
      errors: messages.map((message) => ({
        field: "_transport",
        message,
      })) as WizardValidationIssue[],
      ...(detail ? { detail } : {}),
    }, epoch, 1);
  }

  /** No client to init against. An incomplete install is its own state with
   *  its own remedy; anything else is an engine that would not run. */
  private postUnavailableEngine(error: unknown, epoch: number): void {
    if (error instanceof Error && error.name === "MissingPythonPathError") {
      this.postStep1Errors([INSTALL_STATE_MESSAGE], epoch, error.message);
      return;
    }
    this.postStep1Errors([errorText(error)], epoch);
  }

  /** Fast resolved settings for Step 2; independent of host readiness. */
  private async fetchStep2Settings(
    epoch = this.viewEpoch,
    request = this.beginSettingsRequest(),
  ): Promise<WizardFastSettings | undefined> {
    try {
      const settings = await (await this.resolveClient()).getSettingsResolved();
      if (!this.canPost(epoch, 2) || request !== this.settingsRequestEpoch) {
        return undefined;
      }
      const effective = (settings.effective ?? {}) as Record<string, unknown>;
      const capabilityEnabled = capabilityEnabledFromSettings(settings);
      this.capabilityEnabled = capabilityEnabled;
      return {
        projectFields: projectFieldsFromSettings(settings),
        capabilityEnabled,
        provider: typeof effective.provider === "string" ? effective.provider : undefined,
      };
    } catch {
      if (!this.canPost(epoch, 2) || request !== this.settingsRequestEpoch) {
        return undefined;
      }
      return { projectFields: {}, capabilityEnabled: this.capabilityEnabled };
    }
  }

  /** Return to Step 1 from Step 2. Step-2 form values persist in the retained
   *  webview DOM; we re-hydrate the Step-1 zones (gates, consent) from host
   *  state so a provider change can be made before re-initializing.
   *  Re-submitting re-runs init over the preferences alone (idempotent;
   *  recompose fires, and a provider switch re-wires the new harness); the
   *  imports on page 2 are project content and stay as they are. */
  private async goBackToStep1(): Promise<void> {
    this.setStep(1);
    const epoch = this.viewEpoch;
    const consent = await this.fetchConsent();
    this.postForEpoch("back_to_step1", {
      draft: this.draft,
      consent,
      wizardCommand: this.wizardCommand(),
      newUserCommand: this.newUserCommand(),
    }, epoch, 1);
  }

  /** Finish Setup. Sends no fields: Step-2 values (the text fields and every
   *  capability toggle) are written live as they change, so the form holds a
   *  copy, not the source. Submitting that copy would overwrite whatever landed
   *  after the panel last hydrated — an Assistant write, or the user's own edit
   *  in another surface — with a stale snapshot. */
  private async submitStep2(): Promise<void> {
    const epoch = this.viewEpoch;
    const requestId = randomUUID();
    try {
      const client = await this.resolveClient();
      const polling = this.pollInitProgress(client, epoch, 2, requestId);
      let response: InitProgress["outcome"];
      try {
        response = await client.commitWizardStep2({ client_request_id: requestId });
      } catch (error) {
        polling.stop();
        if (error instanceof BackendHttpError) throw error;
        response = await this.readOutPendingStep2(client, requestId, epoch);
        if (!response) throw error;
      } finally {
        polling.stop();
      }
      if (response?.ok === false) {
        this.postForEpoch("step2_error", { errors: response.errors ?? [] }, epoch, 2);
        return;
      }
      await this.invalidateHostAfterMutation(async () => {
        this.postForEpoch("step2_committed", {}, epoch, 2);
        await this.deps.onCompleted?.();
      });
      this.dispose();
    } catch (error) {
      this.postForEpoch("step2_error", {
        errors: [
          {
            field: "_transport",
            message: step2TransportMessage(errorText(error))
          }
        ] as WizardValidationIssue[]
      }, epoch, 2);
    }
  }

  private async readOutPendingStep2(
    client: BackendClient,
    requestId: string,
    epoch: number,
  ): Promise<InitProgress["outcome"]> {
    let progress = await this.readInitProgress(client);
    let failures = 0;
    while (this.canPost(epoch, 2) && progress?.client_request_id === requestId) {
      if (!progress.active) return progress.outcome;
      this.postInitProgress(progress, epoch, 2);
      await delay(this.initPollIntervalMs());
      if (!this.canPost(epoch, 2)) return undefined;
      const next = await this.readInitProgress(client);
      if (next) {
        failures = 0;
        progress = next;
      } else if (++failures >= INIT_POLL_FAILURE_LIMIT) {
        return undefined;
      }
    }
    return undefined;
  }

  /** Drop error entries for targets the editor no longer carries. A deleted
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

  /** Map a daemon target row to the Step-2 card model. */
  private targetCardModel(row: TargetRow): WizardTargetCard {
    return {
      id: row.id,
      label: row.label,
      type: row.type,
      state: row.state,
      deliverables: row.deliverables || [],
      suggestedStages: row.suggested_stages || [],
      stageRows: splitStageRows(row.suggested_stages || []),
      suggestedNodes: row.suggested_nodes || [],
      suggestedArtifacts: row.suggested_artifacts || [],
      oneOffInstructions: row.one_off_instructions || [],
      makePlan: Boolean(row.make_plan_if_none_present),
      dependencyLabels: row.dependencies || [],
      error: this.errorsByTargetId.get(row.id) ?? null,
    };
  }

  /** Fetch the live target + guidance sets for the Step-2 editors. The guidance
   *  read is applied as the Project Guidance panel applies one: not while a save
   *  is unanswered, and with the entries no answer has listed kept. Its marker
   *  is taken also where the read is dropped, superseded by a later one, so no
   *  save goes out after an answer that did not carry it. */
  private async fetchEntities(
    epoch = this.viewEpoch,
    request = this.beginEntitiesRequest(),
  ): Promise<WizardEntitiesPayload | undefined> {
    try {
      const client = await this.resolveClient();
      const guidanceRead = this.guidanceSaves.beginRead();
      const [targets, guidance, nodeOptions] = await Promise.all([
        client.listTargets(),
        client.projectGuidance(),
        // Node labels feed the suggested-node dropdown; a fresh project may have
        // none, so a failure here must not drop the targets/guidance sets.
        client.listNodeLabels().catch(() => [] as string[]),
      ]);
      this.guidanceSaves.takeMarker(guidanceRead, guidance);
      if (!this.canPost(epoch, 2) || request !== this.entitiesRequestEpoch) {
        return undefined;
      }
      this.guidanceSaves.takeRead(guidanceRead, guidance);
      // Only on a read that answered: the catch below serves an empty set for a
      // failed read, and pruning against that would drop a live refusal.
      this.pruneTargetErrors(targets);
      return {
        targets: targets.map((t) => this.targetCardModel(t)),
        guidance: this.guidanceSaves.entries,
        guidanceErrors: this.guidanceSaves.fieldErrors(),
        nodeOptions,
        targetOptions: targets.map((t) => ({ id: t.id, label: t.label })),
      };
    } catch {
      if (!this.canPost(epoch, 2) || request !== this.entitiesRequestEpoch) {
        return undefined;
      }
      return {
        targets: [],
        guidance: this.guidanceSaves.entries,
        guidanceErrors: this.guidanceSaves.fieldErrors(),
        nodeOptions: [],
        targetOptions: [],
      };
    }
  }

  /** Post the current entity sets to the webview, with optional one-shot hints
   *  (`expandId` to open a fresh card; `focusGuidanceId` to focus a new entry). */
  private async postEntities(
    extra: Record<string, unknown> = {},
    epoch = this.viewEpoch,
  ): Promise<void> {
    const request = this.beginEntitiesRequest();
    const entities = await this.fetchEntities(epoch, request);
    if (entities === undefined || request !== this.entitiesRequestEpoch) {
      return;
    }
    this.postForEpoch("entities", { entities, ...extra }, epoch, 2);
  }

  /** Refresh the Step-2 editors when a target/guidance change lands (SSE). */
  async onEntitiesChanged(): Promise<void> {
    if (!this.hasPanel || this.step !== 2) {
      return;
    }
    await this.postEntities({}, this.viewEpoch);
  }

  /** Re-read the Step-2 project fields when a config change lands (SSE
   *  `settings_changed`). Every write to `research_question` / `conventions`
   *  bumps the settings revision, so this fires for the Assistant's writes as
   *  well as the user's from another surface. The webview adopts a value only
   *  into a clean field, so an edit in progress is never overwritten. */
  async onProjectFieldsChanged(): Promise<void> {
    if (!this.hasPanel || this.step !== 2) {
      return;
    }
    const epoch = this.viewEpoch;
    const request = this.beginSettingsRequest();
    const settings = await this.fetchStep2Settings(epoch, request);
    if (settings === undefined || request !== this.settingsRequestEpoch) {
      return;
    }
    this.postForEpoch("project_fields", { projectFields: settings.projectFields }, epoch, 2);
    this.postForEpoch(
      "capability-settings",
      { capabilityEnabled: settings.capabilityEnabled },
      epoch,
      2,
    );
  }

  private logEntityError(action: string, error: unknown): void {
    this.deps.appendLine(
      `Wizard ${action} failed: ${error instanceof Error ? error.message : String(error)}`
    );
  }

  // ---- Target editor (mirrors the dashboard board, minus board-only chrome) ----

  /** Add an empty draft target, opened expanded for immediate editing — the host
   *  assigns a placeholder label the user renames in the label smart-field. */
  private async createTarget(): Promise<void> {
    const epoch = this.viewEpoch;
    try {
      const client = await this.resolveClient();
      const created = await client.postTargetCreate({ label: "New target", state: "draft" });
      const newId = created?.target?.id;
      await this.postEntities(newId ? { expandId: newId } : {}, epoch);
    } catch (error) {
      this.logEntityError("create target", error);
    }
  }

  private async updateTarget(
    targetId: unknown,
    payload: unknown,
    epoch = this.viewEpoch,
  ): Promise<void> {
    const id = String(targetId ?? "");
    if (!id || !payload || typeof payload !== "object") {
      return;
    }
    try {
      const client = await this.resolveClient();
      const result = await client.postTargetUpdate(id, payload as Record<string, unknown>);
      // A backend rejection (e.g. an unknown dependency label) leaves state
      // unchanged; surface it at the card. Recorded BEFORE postEntities, which
      // is what carries it to the card.
      if (result && result.ok === false) {
        this.errorsByTargetId.set(
          id,
          targetErrorText(result.errors) || "Could not save the change.",
        );
      } else {
        this.errorsByTargetId.delete(id);
      }
      await this.postEntities({}, epoch);
    } catch (error) {
      // A thrown (non-400) rejection — e.g. a 409 — surfaces at the card too,
      // matching the dashboard, so the edit does not vanish unexplained.
      this.logEntityError("update target", error);
      this.errorsByTargetId.set(
        id,
        error instanceof Error ? error.message : String(error),
      );
      await this.postEntities({}, epoch);
    }
  }

  /** Apply an in-place edit to the ordered suggested Stages and persist the
   *  canonical `suggested_stages` field from a fresh daemon read. */
  private async writeStageChange(
    targetId: string,
    mutate: (rows: string[]) => void,
  ): Promise<TargetEnvelope> {
    const client = await this.resolveClient();
    const target = (await client.listTargets()).find((t) => t.id === targetId);
    const rows = splitStageRows(target?.suggested_stages || []);
    mutate(rows);
    const suggestedStages = rows.map((row) => String(row).trim()).filter(Boolean);
    return client.postTargetUpdate(targetId, {
      suggested_stages: suggestedStages,
    });
  }

  private async handleStageTextSave(
    stage: { targetId: string; index: number },
    value: string,
  ): Promise<void> {
    const epoch = this.viewEpoch;
    const text = String(value ?? "");
    const fieldId = `stage:${stage.targetId}:${stage.index}`;
    try {
      const result = await this.writeStageChange(stage.targetId, (rows) => {
        if (stage.index < rows.length) {
          rows[stage.index] = text;
        } else if (text.trim()) {
          rows.push(text);
        }
      });
      // A rejection surfaces at the Stage field, not as a saved edit.
      if (result && result.ok === false) {
        const reply = smartFieldError(
          fieldId,
          targetErrorText(result.errors) || "Could not save the Stage.",
        );
        this.postForEpoch(reply.type, reply.payload, epoch, 2);
        return;
      }
      this.ackSmartField(fieldId, epoch, 2);
      await this.postEntities({}, epoch);
    } catch (error) {
      const reply = smartFieldError(
        fieldId,
        error instanceof Error ? error.message : String(error),
      );
      this.postForEpoch(reply.type, reply.payload, epoch, 2);
    }
  }

  private async transitionTarget(targetId: unknown, toState: unknown): Promise<void> {
    const epoch = this.viewEpoch;
    const id = String(targetId ?? "");
    const to = String(toState ?? "");
    if (!id || !to) {
      return;
    }
    try {
      const client = await this.resolveClient();
      // Accept (draft → ready) readies + focuses the target; refuse an
      // incomplete draft inline — red text at each offending field plus a
      // summary by the button — rather than a corner toast. The backend
      // deliverables gate stays the authority (backstop below).
      if (to === "ready") {
        const targets = (await client.listTargets()).map((t) => this.targetCardModel(t));
        const target = targets.find((t) => t.id === id);
        if (target && target.state === "draft") {
          const issues = validateTargetReady(target, targets);
          if (issues) {
            for (const fieldError of issues.fieldErrors) {
              const reply = smartFieldError(`target:${id}:${fieldError.field}`, fieldError.message);
              this.postForEpoch(reply.type, reply.payload, epoch, 2);
            }
            this.errorsByTargetId.set(id, issues.summary);
            await this.postEntities({}, epoch);
            return;
          }
        }
      }
      const result = await client.transitionTarget(id, to);
      if (result && result.ok === false) {
        this.errorsByTargetId.set(
          id,
          targetErrorText(result.errors) || "Could not move target",
        );
        await this.postEntities({}, epoch);
        return;
      }
      this.errorsByTargetId.delete(id);
      await this.postEntities({}, epoch);
    } catch (error) {
      this.logEntityError("transition target", error);
    }
  }

  private async deleteTarget(targetId: unknown, label: unknown): Promise<void> {
    const epoch = this.viewEpoch;
    const id = String(targetId ?? "");
    if (!id) {
      return;
    }
    let client: BackendClient;
    try {
      client = await this.resolveClient();
    } catch (error) {
      this.logEntityError("delete target", error);
      return;
    }
    // Read the live target set so the warning can name any targets whose
    // dependency on this one the delete would drop (the store repairs it).
    const targets = await client.listTargets();
    const victim = targets.find((t) => t.id === id);
    const victimLabel = victim?.label ?? String(label || id);
    const dependents = victim ? dependentLabels(victim, targets) : [];
    // The dry run first, as on the dashboard: the confirmation names the husks
    // and Stages the delete takes, and a refusal reaches the card rather than
    // arriving after the user has said yes.
    let removes: TargetDeleteRemovals | undefined;
    try {
      const preview = await client.previewTargetDelete(id);
      if (preview && preview.ok === false) {
        this.errorsByTargetId.set(
          id,
          targetErrorText(preview.errors) || "Could not delete the target.",
        );
        await this.postEntities({}, epoch);
        return;
      }
      removes = preview?.removes;
    } catch (error) {
      this.logEntityError("delete target", error);
      return;
    }
    const confirm = await vscode.window.showWarningMessage(
      deleteConfirmationMessage(victimLabel, dependents, removes),
      { modal: true },
      "Delete"
    );
    if (confirm !== "Delete") {
      return;
    }
    try {
      await client.deleteTarget(id);
      this.errorsByTargetId.delete(id);
      await this.postEntities({}, epoch);
    } catch (error) {
      this.logEntityError("delete target", error);
    }
  }

  // ---- Guidance editor (mirrors the standalone Project Guidance panel) --------

  /** Add a blank entry, held host-side until its first content flush; focus it. */
  private async addGuidanceEntry(): Promise<void> {
    const epoch = this.viewEpoch;
    const id = this.guidanceSaves.add();
    await this.postEntities({ focusGuidanceId: id }, epoch);
  }

  private async toggleGuidance(id: unknown, enabled: unknown): Promise<void> {
    await this.guidanceAction(() => this.guidanceSaves.setEnabled(String(id ?? ""), Boolean(enabled)));
  }

  private async deleteGuidance(id: unknown): Promise<void> {
    await this.guidanceAction(() => this.guidanceSaves.remove(String(id ?? "")));
  }

  private async moveGuidance(id: unknown, dir: unknown): Promise<void> {
    await this.guidanceAction(() => this.guidanceSaves.move(String(id ?? ""), dir === "up" ? -1 : 1));
  }

  /** An Enabled click, a Delete or a move: its save, and the failure shown
   *  where it was not saved. */
  private async guidanceAction(ask: () => ProjectGuidanceSave | null): Promise<void> {
    const epoch = this.viewEpoch;
    try {
      await this.persistGuidance(ask, epoch);
    } catch (error) {
      this.logEntityError("update guidance", error);
      const text = error instanceof Error ? error.message : String(error);
      vscode.window.showErrorMessage(
        error instanceof GuidanceNotSaved ? text : `${GUIDANCE_ACTION_FAILED}${text}`,
      );
    }
  }

  /** A guidance smart-field edit. Emptying a stored entry's content is refused
   *  and the stored text kept; a still-blank new entry stays host-side. */
  private async applyGuidanceField(
    entryId: string,
    field: string,
    value: string,
    epoch = this.viewEpoch,
  ): Promise<void> {
    if (this.guidanceSaves.emptiesStoredContent(entryId, field, value)) {
      this.guidanceSaves.forgetRefusal(entryId, field);
      throw new Error(GUIDANCE_SAVE_TEXT.emptiedContent);
    }
    await this.persistGuidance(
      () => this.guidanceSaves.edit(entryId, field, value),
      epoch,
      { id: entryId, field, value },
    );
  }

  /** Ask for a save and send it behind the saves asked before it, then show
   *  the list. A save the step may not send, or one that fails or is refused,
   *  is not sent again: the list is read again and shown, a field's typed
   *  text and its error kept where the field has not been edited since, and
   *  the failure thrown. */
  private async persistGuidance(
    ask: () => ProjectGuidanceSave | null,
    epoch: number,
    typed?: { id: string; field: string; value: string },
  ): Promise<void> {
    let asked: number | undefined;
    try {
      const body = ask();
      if (typed) {
        asked = this.guidanceSaves.askOf(typed.id, typed.field);
      }
      if (body) {
        await this.guidanceSaves.send(body, async (sent) => (await this.resolveClient()).updateProjectGuidance(sent));
      }
    } catch (error) {
      if (typed && !(error instanceof GuidanceEntryNotHeld)) {
        const text = error instanceof Error ? error.message : String(error);
        this.guidanceSaves.refuseField(typed.id, typed.field, typed.value, text, asked);
      }
      await this.postEntities({}, epoch);
      throw error;
    }
    await this.postEntities({}, epoch);
  }

  /** Route a smart-field flush. Every field writes live to the daemon: target and
   *  guidance to their own entities, and the Step-2 project fields
   *  (`wizard:research_question`, `wizard:conventions`) straight to config — there
   *  is no draft to stage them in, so what the user types is the value. */
  private async handleSmartFieldSave(message: { fieldId: string; value: string }): Promise<void> {
    const epoch = this.viewEpoch;
    const target = parseTargetFieldId(message.fieldId);
    const guidance = target ? null : parseGuidanceFieldId(message.fieldId);
    const wizardField = !target && !guidance ? parseWizardFieldId(message.fieldId) : null;
    if (!target && !guidance && !wizardField) {
      this.ackSmartField(message.fieldId, epoch, 2);
      return;
    }
    if (wizardField) {
      await this.saveWizardField(message.fieldId, wizardField, message.value, epoch);
      return;
    }
    try {
      if (target) {
        const client = await this.resolveClient();
        const result = await client.postTargetUpdate(target.targetId, {
          [target.field]: coerceTargetFieldValue(target.field, message.value),
        });
        // A 400-class rejection returns {ok:false} (not thrown); surface it at
        // the field so the edit doesn't silently un-stick as if it saved.
        if (result && result.ok === false) {
          const reply = smartFieldError(
            message.fieldId,
            targetErrorText(result.errors) || "Could not save the change.",
          );
          this.postForEpoch(reply.type, reply.payload, epoch, 2);
          return;
        }
        this.ackSmartField(message.fieldId, epoch, 2);
        await this.postEntities({}, epoch);
      } else if (guidance) {
        await this.applyGuidanceField(guidance.entryId, guidance.field, message.value, epoch);
        this.ackSmartField(message.fieldId, epoch, 2);
      }
    } catch (error) {
      const text = error instanceof Error ? error.message : String(error);
      this.deps.appendLine(`Wizard: smart-field save failed: ${text}`);
      if (error instanceof GuidanceEntryNotHeld) {
        // The entry's card has left the page: the field is no place to say so.
        vscode.window.showErrorMessage(text);
      }
      const reply = smartFieldError(message.fieldId, text);
      this.postForEpoch(reply.type, reply.payload, epoch, 2);
    }
  }

  private ackSmartField(fieldId: string, epoch = this.viewEpoch, step?: 1 | 2): void {
    const reply = smartFieldSaved(fieldId, null);
    this.postForEpoch(reply.type, reply.payload, epoch, step);
  }

  /** Toggle one capability live. One config path per checkbox — never the whole
   *  `capabilities` map, which the write surface refuses and which would wipe the
   *  siblings a partial map omits. */
  private async setCapability(capabilityId: string, enabled: boolean): Promise<void> {
    if (!capabilityId || WIZARD_EXCLUDED_CAPABILITY_IDS.has(capabilityId)) {
      return;
    }
    const epoch = this.viewEpoch;
    // Host freshness is not a precondition for this write. The row's identity
    // is a capability id, which does not go stale, and the daemon validates and
    // owns the result — the same live-write contract the Step-2 text fields
    // follow. Gating on the host report instead holds the control for as long
    // as a refresh takes, over a write that answers in milliseconds.
    if (!this.canPost(epoch, 2)) {
      return;
    }
    try {
      const client = await this.resolveClient();
      await client.patchSetting(`capabilities.${capabilityId}.enabled`, enabled);
      // The write succeeded, so synchronously dirty the shared host result
      // before fast persisted values settle and a replacement load is queued.
      await this.invalidateHostAfterMutation(() => this.refreshStep2Fast(epoch));
    } catch (error) {
      this.deps.appendLine(
        `Capability toggle failed: ${error instanceof Error ? error.message : String(error)}`
      );
      // The click is showing a value the project does not hold. Drop the
      // optimistic state so the row falls back to the last value the daemon
      // confirmed.
      this.postForEpoch("capability-write-failed", { capabilityId }, epoch, 2);
    }
  }

  /** Persist one Step-2 project field to config as the user types.
   *
   *  `conventions` is a newline-joined textarea; the daemon's shared validator
   *  splits it into a list, so the live save and a headless list write converge
   *  on the same stored shape. */
  private async saveWizardField(
    fieldId: string,
    field: string,
    value: string,
    epoch = this.viewEpoch,
  ): Promise<void> {
    try {
      const client = await this.resolveClient();
      await client.patchSetting(field, value);
      this.ackSmartField(fieldId, epoch, 2);
    } catch (error) {
      const reply = smartFieldError(
        fieldId,
        error instanceof Error ? error.message : String(error)
      );
      this.postForEpoch(reply.type, reply.payload, epoch, 2);
    }
  }

  /** Refresh only fast persisted Step-2 data after a local settings mutation. */
  private async refreshStep2Fast(epoch: number): Promise<void> {
    const request = this.beginSettingsRequest();
    const settings = await this.fetchStep2Settings(epoch, request);
    if (settings === undefined || request !== this.settingsRequestEpoch) {
      // Latest-request-wins: a rapid later mutation superseded this echo. Any
      // optimistic pendingCapability entry this read would have retired is
      // reconciled by the superseding echo instead (it checks every pending
      // key) or by the host repaint invalidateHostAfterMutation always
      // schedules.
      return;
    }
    this.postForEpoch(
      "project_fields",
      { projectFields: settings.projectFields },
      epoch,
      2,
    );
    this.postForEpoch(
      "capability-settings",
      { capabilityEnabled: settings.capabilityEnabled },
      epoch,
      2,
    );
  }

  /** The human-facing wizard-guide command for the chosen harness (Codex `$`,
   *  Claude Code `/`, OpenCode as the installed version spells it; bare for an
   *  unknown/unset provider). */
  private wizardCommand(): string {
    return `${this.skillPrefix()}openphysics-wizard`;
  }

  /** The first-time walkthrough command, same harness prefix. */
  private newUserCommand(): string {
    return `${this.skillPrefix()}openphysics-new-user`;
  }

  /** The drafted provider's prefix: the daemon's served one when the served
   *  provider is the drafted one, else the fallback table. */
  private skillPrefix(): string {
    return skillCommandPrefix(this.draft.provider, this.deps.providerCapabilities?.());
  }

  protected handleError(error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    this.deps.appendLine(`Wizard panel error: ${message}`);
  }

  protected renderHtml(webview: vscode.Webview): string {
    const scriptNonce = nonce();
    const katex = smartFieldKatexAssets(this.deps.context, webview);
    const smartField = smartFieldScriptUri(this.deps.context, webview);
    return /* html */ `
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${scriptNonce}'; style-src 'unsafe-inline' ${webview.cspSource}; font-src ${webview.cspSource} data:;" />
  <link rel="stylesheet" href="${katex.cssHref}" />
  <style>
    ${baseStyles()}
    ${smartFieldStyles()}
    ${targetEditorStyles()}
    ${guidanceEditorStyles()}
    /* A wizard is a form: hold a readable column instead of stretching fields
       across however wide the editor pane happens to be. */
    body { max-width: 860px; margin: 0 auto; padding: 16px 20px 40px; box-sizing: border-box; }
    .step { display: none; }
    .step.active { display: block; }
    h2 { margin-bottom: 8px; }
    label { display: block; margin: 10px 0 4px; font-weight: 600; }
    input[type=text], input[type=number], select, textarea {
      width: 100%; padding: 6px 8px; font: inherit; box-sizing: border-box;
    }
    textarea { min-height: 5em; resize: vertical; }
    .row { display: flex; gap: 12px; flex-wrap: wrap; }
    .row > div { flex: 1; min-width: 200px; }
    .actions { margin-top: 14px; display: flex; gap: 8px; }
    .actions button[disabled] { opacity: 0.5; cursor: not-allowed; }
    .actions button.link-button {
      background: none; border: none; padding: 6px 4px;
      color: var(--vscode-textLink-foreground); cursor: pointer;
      font: inherit; text-decoration: underline; opacity: 0.8;
    }
    .info code {
      padding: 1px 5px; border-radius: 4px; font-family: var(--vscode-editor-font-family, monospace);
      background: var(--vscode-textCodeBlock-background); color: var(--vscode-textPreformat-foreground, var(--vscode-foreground));
      white-space: nowrap;
    }
    .errors { color: var(--vscode-errorForeground); margin: 8px 0; }
    .error-detail { font-size: 11px; opacity: 0.8; margin-top: 4px; }
    .info { color: var(--vscode-descriptionForeground); margin: 8px 0; }
    .pill { display: inline-block; padding: 2px 6px; border-radius: 8px; background: var(--vscode-badge-background); color: var(--vscode-badge-foreground); font-size: 11px; margin-right: 6px; }
    .capability-row { display: flex; gap: 6px; align-items: center; margin: 0; }
    .cap-list { display: flex; flex-wrap: wrap; gap: 6px 18px; margin: 4px 0; }
    .cap-status { color: var(--vscode-descriptionForeground); font-size: 12px; margin-top: 4px; }
    .cap-unavailable label { opacity: 0.5; }
    .cap-info { display: inline-flex; align-items: center; justify-content: center; width: 13px; height: 13px; border-radius: 50%; border: 1px solid currentColor; font-size: 9px; font-style: italic; line-height: 1; cursor: help; opacity: 0.5; flex: none; }
    .cap-info:hover { opacity: 0.85; }
    .copy-cmd { background: none; border: none; cursor: pointer; color: var(--vscode-descriptionForeground); opacity: 0.6; font-size: 12px; padding: 0 2px; vertical-align: baseline; }
    .copy-cmd:hover { opacity: 1; color: var(--vscode-foreground); }
    .entity-hint { color: var(--vscode-descriptionForeground); font-size: 11px; font-weight: normal; }
    .editor-empty { color: var(--vscode-descriptionForeground); font-size: 12px; padding: 4px 0; }
    .editor-add { margin: 6px 0 2px; }
    /* The wizard hosts the editor cards inside a narrower column than the
       dashboard; the detail's smart-fields fill the available width. */
    .detail .op-sf, .detail select { width: 100%; }
    .zone { border: 1px solid var(--vscode-panel-border, rgba(127,127,127,0.25)); border-radius: 6px; padding: 10px 12px; margin: 12px 0; }
    .zone-title { font-weight: 700; font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; color: var(--vscode-descriptionForeground); margin-bottom: 6px; }
    .zone-subtitle { color: var(--vscode-descriptionForeground); font-size: 11px; margin: 0 0 8px; }
    .consent-row { display: flex; gap: 8px; align-items: flex-start; margin: 6px 0; }
    .consent-row input[type=checkbox] { margin-top: 3px; width: auto; }
    .consent-row label { font-weight: normal; margin: 0; }
    .consent-help { color: var(--vscode-descriptionForeground); font-size: 12px; }
    ${listRowStyles()}
    .onboard-list, .share-list { margin: 6px 0 0; }
    .import-actions { margin-top: 4px; }
    .share-block { margin-top: 12px; border-top: 1px solid var(--vscode-editorWidget-border, rgba(128,128,128,0.25)); padding-top: 8px; }
    .share-support { color: var(--vscode-descriptionForeground); }
    .share-add { display: flex; gap: 6px; align-items: center; }
    .share-add input { flex: 1; padding: 3px 6px; background: var(--vscode-input-background); color: var(--vscode-input-foreground); border: 1px solid var(--vscode-input-border, transparent); border-radius: 2px; font-size: 12px; }
    .spinner {
      display: inline-block; width: 14px; height: 14px;
      border: 2px solid var(--vscode-foreground);
      border-right-color: transparent;
      border-radius: 50%;
      animation: spin 0.8s linear infinite;
      vertical-align: middle; margin-right: 6px;
    }
    @keyframes spin { to { transform: rotate(360deg); } }
    /* Codex hook gate, standing at the head of Step 2 above the form. Faded
       (.info) while it resolves and once it has; the unresolved branches stand
       the red explanation (.errors) beside a header and its two actions. Both
       named styles carry their own block margin, which the box supplies. */
    .hooks-box { margin: 0 0 12px; font-size: 12px; }
    .hooks-box .info, .hooks-box .errors { margin: 0; }
    .hooks-line { display: flex; align-items: center; }
    .hooks-split { display: flex; gap: 12px; align-items: flex-start; }
    .hooks-text { flex: 1; min-width: 0; }
    .hooks-side { flex: none; max-width: 45%; }
    .hooks-header { font-weight: 600; margin-bottom: 4px; }
    .hooks-box .hooks-note { margin-bottom: 4px; }
    .hooks-actions { display: flex; gap: 6px; flex-wrap: wrap; }
    .hooks-actions button { font: inherit; font-size: 12px; padding: 2px 8px; }
    .hooks-actions button[disabled] { opacity: 0.5; cursor: not-allowed; }
    .hooks-fail { margin-top: 6px; }
  </style>
</head>
<body>
  <h2>Initialize OpenPhysics project</h2>
  <p>
    <span class="pill" id="stepLabel">Step 1 of 2</span>
  </p>

  <section class="step active" id="step1">
    <div class="zone">
      <div class="zone-title">Setup</div>
      <p class="info">
        Select the provider (agent harness) you'd like to use and your
        preferred operating mode.  You can change this later.
      </p>
      <div class="field-wrap">
        <label for="provider">Provider</label>
        <select id="provider">
          ${optionTags(PROVIDER_MEMBERS, PROVIDER_LABELS)}
        </select>
      </div>
      <div class="field-wrap">
        <label for="assistant_orchestrator">Assistant / Orchestrator <span class="cap-info" title="Split runs the agent you discuss physics with (the Assistant) separately from the agent that executes work in OpenPhysics (the Orchestrator): more token-efficient, but two chat threads to manage. Joint merges them into one thread: simpler, but typically less efficient." aria-hidden="true">i</span></label>
        <select id="assistant_orchestrator">
          ${optionTags(ASSISTANT_ORCHESTRATOR_MEMBERS, ASSISTANT_ORCHESTRATOR_LABELS, ASSISTANT_ORCHESTRATOR_DEFAULT)}
        </select>
      </div>
    </div>

    <div class="zone" id="consentZone" style="display:none">
      <div class="zone-title">Integration consent</div>
      <p class="info">
        OpenPhysics works better with your provider when it can follow your
        agents' work and act alongside them. Choose what to allow — you can
        change these anytime in Settings.
      </p>
      <div class="consent-row">
        <input type="checkbox" id="consentTranscript" checked />
        <label for="consentTranscript">Read provider transcripts<span class="consent-help"> — to track the agents' work in OpenPhysics</span></label>
      </div>
      <div class="consent-row">
        <input type="checkbox" id="consentWhitelist" checked />
        <label for="consentWhitelist">Auto-approve OpenPhysics tools<span class="consent-help"> — skip per-tool approval prompts in your provider</span></label>
        <span class="cap-info" title="Caution: Codex subagents can block silently on tool approval without this setting." aria-label="Caution: Codex subagents can block silently on tool approval without this setting.">i</span>
      </div>
      <div class="consent-row">
        <input type="checkbox" id="consentDontAsk" />
        <label for="consentDontAsk">Don't ask again for new projects</label>
      </div>
    </div>

    <div class="errors" id="errors1"></div>
    <div class="actions">
      <button id="submit1">Initialize Project</button>
    </div>
  </section>

  <section class="step" id="loading">
    <p><span class="spinner" id="loadingSpinner" hidden></span><span id="loadingStage">⟳ Starting the OpenPhysics engine…</span></p>
    <p class="info" id="loadingBanner" hidden>⟳ The engine is still setting up your project — reconnected.</p>
  </section>

  <section class="step" id="step2">
    <div class="hooks-box" id="codexHooks" hidden></div>
    <p class="info">
      Fill in the details below to tell OpenPhysics what you want to get started with.
      Or type <code id="wizCmd">/openphysics-wizard</code><button class="copy-cmd" data-copy-cmd title="Copy to clipboard" aria-label="Copy command to clipboard">⧉</button> in your provider's chat to talk it
      through with the assistant, which can draft these entries for you.
    </p>
    <p class="info">
      ⚠ Chat threads started before this step won't pick up OpenPhysics — start a new one. To carry over earlier work, ask the agent to read the prior chat's transcript.
    </p>
    <p class="info">
      First time with OpenPhysics? Type <code id="newUserCmd">/openphysics-new-user</code><button class="copy-cmd" data-copy-cmd title="Copy to clipboard" aria-label="Copy command to clipboard">⧉</button> in your provider's chat for a guided walkthrough of the workflow and surfaces.
    </p>
    <div class="zone">
      <div class="zone-title">Research question</div>
      <div class="field-wrap" data-field="research_question">
        <div class="sf-host" data-sf-field="research_question"></div>
      </div>
    </div>
    <div class="zone">
      <div class="zone-title">Bring your work <span class="entity-hint">optional</span> <span class="cap-info" title="${escapeHtml(BUILD_UPON_EXPLANATION)}" aria-label="Build-upon toggle explanation">i</span></div>
      <p class="info">
        Project already started? Import notes or files to start from. Each one
        is copied into the project and proposed as a target to review and build
        on. Your originals stay untouched.
      </p>
      <div class="actions import-actions">
        <button id="pickFiles" class="link-button">+ Add files…</button>
        <button id="pickFolder" class="link-button">+ Add folders…</button>
      </div>
      <div id="onboardList" class="onboard-list"></div>
      <div class="share-block">
        <p class="info">
          Already explored the idea in a web chat? Paste a ChatGPT or Claude
          share link and OpenPhysics imports the conversation as a transcript
          to review. <span class="share-support">Supported: chatgpt.com/share,
          claude.ai/share.</span>
        </p>
        <div class="share-add">
          <input id="shareLinkInput" type="text"
                 placeholder="https://chatgpt.com/share/…" />
          <button id="addShareLink" class="link-button">+ Add link</button>
        </div>
        <div id="shareLinkList" class="share-list"></div>
      </div>
    </div>
    <div class="zone">
      <div class="zone-title">Targets</div>
      <div class="zone-subtitle">Set specific objectives for OpenPhysics to work through.</div>
      <div class="field-wrap">
        <div id="targetBoard"></div>
        <div class="editor-add"><button id="addTarget" class="secondary">+ Add target</button></div>
      </div>
    </div>
    <div class="zone">
      <div class="zone-title">Conventions</div>
      <div class="zone-subtitle">One per line.</div>
      <div class="field-wrap" data-field="conventions">
        <div class="sf-host" data-sf-field="conventions"></div>
      </div>
    </div>
    <div class="zone">
      <div class="zone-title">Project guidance</div>
      <div class="zone-subtitle">Standing instructions the agents follow.</div>
      <div class="field-wrap">
        <div id="guidanceEntries"></div>
        <div class="editor-add"><button id="addGuidance" class="secondary">+ Add entry</button></div>
      </div>
    </div>
    <div class="zone">
      <div class="zone-title">Capabilities</div>
      <div class="zone-subtitle">Tools and utilities your agents can use while working.</div>
      <div class="field-wrap" data-field="capabilities">
        <div id="capList" class="cap-list">Loading capabilities…</div>
        <div id="capStatus" class="cap-status" aria-live="polite"></div>
      </div>
    </div>
    <div class="errors" id="errors2"></div>
    <div class="info" id="status2" aria-live="polite"></div>
    <div class="actions">
      <button id="back2" class="secondary">← Back</button>
      <button id="submit2">Finish Setup</button>
    </div>
  </section>

  <script nonce="${scriptNonce}" src="${katex.scriptSrc}"></script>
  <script nonce="${scriptNonce}" src="${smartField}"></script>
  <script nonce="${scriptNonce}">${listRowClientScript()}</script>
  <script nonce="${scriptNonce}">
    const vscode = acquireVsCodeApi();
    OPSmartField.init(vscode);
    const sfHandles = {};
    // Target editor field specs + types, shared with the dashboard board.
    const TARGET_FIELDS = ${JSON.stringify(TARGET_FIELD_SPECS)};
    const TARGET_TYPES = ${JSON.stringify([...TARGET_TYPE_MEMBERS])};
    const STATE_HOVERS = ${JSON.stringify(TARGET_STATE_HOVERS)};
    const TYPE_HOVERS = ${JSON.stringify(TARGET_TYPE_HOVERS)};
    // Live Step-2 entity sets + per-card disclosure state (which target cards are
    // expanded, which have "More fields" open), keyed by id. One-shot focus hints
    // ride a render: a freshly-created target focuses its label, a new guidance
    // entry focuses its content.
    let entityState = { targets: [], guidance: [], nodeOptions: [], targetOptions: [] };
    const expanded = {};
    const moreOpen = {};
    // Per-card errors this webview raised itself, overlaying the card model's
    // own error field until the next posted entity set answers for that card.
    const localTargetErrors = {};
    let focusTargetField = null;
    let focusGuidanceId = null;

    function showStep(n) {
      document.getElementById('step1').classList.toggle('active', n === 1);
      document.getElementById('loading').classList.toggle('active', n === 'loading');
      document.getElementById('step2').classList.toggle('active', n === 2);
      if (n === 1 || n === 2) {
        document.getElementById('stepLabel').textContent = 'Step ' + n + ' of 2';
      } else {
        document.getElementById('stepLabel').textContent = '…';
      }
    }

    /** Back to the pre-engine line: a retry starts from "nothing has run yet"
     *  rather than from wherever the abandoned attempt got to. */
    function resetLoading() {
      document.getElementById('loadingSpinner').hidden = true;
      document.getElementById('loadingStage').textContent = '⟳ Starting the OpenPhysics engine…';
      document.getElementById('loadingBanner').hidden = true;
    }

    /** The harness name as the user picked it, for the setup-stage line. */
    function providerLabel() {
      const select = document.getElementById('provider');
      if (!select) return '';
      const option = select.selectedOptions && select.selectedOptions[0];
      return option ? option.textContent : select.value;
    }

    /** One staged line per daemon stage. Stages a re-init short-circuits simply
     *  never arrive, so the display is label-based with no ordinals. */
    function renderInitProgress(stage, step = 1) {
      const line = document.getElementById(step === 1 ? 'loadingStage' : 'status2');
      if (step === 1) document.getElementById('loadingSpinner').hidden = false;
      if (stage === 'creating') {
        line.innerHTML = 'Creating <code>.openphysics/</code> — project database and configuration…';
      } else if (stage === 'capabilities') {
        line.textContent = 'Detecting installed capabilities (computer algebra, LaTeX, literature)…';
      } else if (stage === 'provider_setup') {
        line.textContent = 'Wiring OpenPhysics into ' + providerLabel() + '…';
      } else if (stage === 'composing') {
        line.textContent = 'Composing agent roles and skills…';
      } else if (stage === 'finalize') {
        line.textContent = 'Finishing up…';
      }
    }

    function collectStep1() {
      return {
        provider: document.getElementById('provider').value,
        assistant_orchestrator: document.getElementById('assistant_orchestrator').value
      };
    }

    function hydrateStep1(draft) {
      if (!draft) return;
      if (draft.provider) document.getElementById('provider').value = draft.provider;
      if (draft.assistant_orchestrator) {
        document.getElementById('assistant_orchestrator').value = draft.assistant_orchestrator;
      }
    }

    function collectConsent() {
      const zone = document.getElementById('consentZone');
      if (!zone || zone.style.display === 'none') return null;
      return {
        transcript_reading: document.getElementById('consentTranscript').checked,
        auto_whitelist_tools: document.getElementById('consentWhitelist').checked,
        dont_ask_again: document.getElementById('consentDontAsk').checked
      };
    }

    function hydrateConsent(consent) {
      const zone = document.getElementById('consentZone');
      if (!zone) return;
      if (!consent || !consent.needed) { zone.style.display = 'none'; return; }
      zone.style.display = '';
      document.getElementById('consentTranscript').checked = consent.transcript_reading !== false;
      document.getElementById('consentWhitelist').checked = consent.auto_whitelist_tools !== false;
    }

    // ---- Codex hook gate ------------------------------------------------------
    // Codex approves hooks only in its own settings, so the wizard can report
    // and register but never approve. Initialize Project stays disabled until
    // every required hook is approved or the user takes sequential mode.
    const HOOKS_REGISTERED_TEXT = 'OpenPhysics requires hooks to function normally. In Codex these need to be approved manually: open the Codex settings from its sidebar and approve them under Hooks. We cannot approve them for you. OpenPhysics can run with a degraded feature-set in sequential mode.';
    const HOOKS_UNREGISTERED_TEXT = 'OpenPhysics requires hooks to function normally. This requires a 2-step one-time setup process. OpenPhysics can run with a degraded feature-set in sequential mode.';
    const HOOKS_ACTION_MESSAGE = {
      check: 'codex-hooks-check',
      register: 'codex-hooks-register',
      sequential: 'codex-hooks-sequential'
    };

    // 'hidden' (provider is not codex) | 'checking' (no reading yet) | 'loaded'.
    let hooksPhase = 'hidden';
    let hooksSnapshot = null;
    // The error of the last reply that carried one, until a reply carries a
    // reading and none.
    let hooksError = '';
    // The registration's error, as the last reply posted it.
    let hooksRegistrationError = '';
    // The button whose click asked for the reply now awaited; a later click
    // replaces it, and every reply clears it.
    let hooksAsker = null;
    // The note that a recheck found the reading the box already showed.
    let hooksNote = '';

    function normalizeHooks(raw) {
      const h = raw && typeof raw === 'object' ? raw : {};
      const approved = Number(h.approved);
      const total = Number(h.total);
      return {
        registered: h.registered === true,
        approved: Number.isFinite(approved) && approved > 0 ? Math.floor(approved) : 0,
        total: Number.isFinite(total) && total > 0 ? Math.floor(total) : 0,
        verdict: typeof h.verdict === 'string' ? h.verdict : 'unknown',
        sequential_active: h.sequential_active === true
      };
    }

    function hooksAllApproved(h) {
      return Boolean(h && h.registered && h.total > 0 && h.approved === h.total);
    }

    function hooksResolved(h) {
      return hooksAllApproved(h) || Boolean(h && h.sequential_active);
    }

    /** Two readings alike in everything the box draws from them. */
    function sameHooksReading(a, b) {
      return a.registered === b.registered
        && a.approved === b.approved
        && a.total === b.total
        && a.sequential_active === b.sequential_active;
    }

    /** The box's one error line: the last reply's error where there is one,
     *  the registration's otherwise. */
    function hooksErrorLine() {
      const shown = hooksError || hooksRegistrationError;
      return shown ? '<div class="errors hooks-fail">' + esc(shown) + '</div>' : '';
    }

    function renderCodexHooks() {
      const box = document.getElementById('codexHooks');
      if (!box) return;
      if (hooksPhase === 'hidden') { box.hidden = true; box.innerHTML = ''; return; }
      box.hidden = false;
      if (hooksPhase === 'checking') {
        box.innerHTML = '<div class="info hooks-line"><span class="spinner"></span>checking codex hook settings</div>';
        return;
      }
      const h = hooksSnapshot;
      if (hooksAllApproved(h)) { box.innerHTML = '<div class="info">✓ Hooks approved.</div>' + hooksErrorLine(); return; }
      if (h && h.sequential_active) { box.innerHTML = '<div class="info">Sequential mode active.</div>' + hooksErrorLine(); return; }
      const registered = Boolean(h && h.registered);
      // While a registration's error stands over registered hooks, the
      // registration is offered again beside the check.
      const actions = registered
        ? '<button data-hooks-act="check">Check hooks now</button>' +
          (hooksRegistrationError ? '<button data-hooks-act="register">Register hooks</button>' : '')
        : '<button data-hooks-act="register">Register hooks</button>';
      box.innerHTML =
        '<div class="hooks-split">' +
          '<div class="errors hooks-text">' +
            esc(registered ? HOOKS_REGISTERED_TEXT : HOOKS_UNREGISTERED_TEXT) +
          '</div>' +
          '<div class="hooks-side">' +
            '<div class="errors hooks-header">' +
              (registered
                ? esc(h.approved) + ' of ' + esc(h.total) + ' required hooks approved'
                : esc('hooks need to be registered')) +
            '</div>' +
            (hooksNote ? '<div class="info hooks-note">' + esc(hooksNote) + '</div>' : '') +
            '<div class="hooks-actions">' +
              actions +
              '<button data-hooks-act="sequential">Use sequential mode</button>' +
            '</div>' +
          '</div>' +
        '</div>' +
        hooksErrorLine();
      wireCodexHooks(box);
    }

    function wireCodexHooks(box) {
      box.querySelectorAll('[data-hooks-act]').forEach(function (btn) {
        btn.addEventListener('click', function () {
          // Only the acted button locks, so "Use sequential mode" stays live
          // through a check or a registration and the gate cannot dead-end.
          // Nothing is redrawn until the reply, so the lock holds; the note
          // leaves the box at once, its reading now being asked again.
          if (btn.disabled) return;
          btn.disabled = true;
          hooksAsker = btn.getAttribute('data-hooks-act');
          hooksNote = '';
          const note = box.querySelector('.hooks-note');
          if (note) note.remove();
          vscode.postMessage({ type: HOOKS_ACTION_MESSAGE[hooksAsker] });
        });
      });
    }

    /** Open the gate's reading for the Step 2 now showing. The project exists by
     *  this point, so every action the flow offers can actually run. Codex
     *  starts a fresh reading, its first request saying it is an arrival;
     *  anything else keeps the box out of the page. */
    function syncCodexHooks() {
      const select = document.getElementById('provider');
      hooksSnapshot = null;
      hooksError = '';
      hooksRegistrationError = '';
      hooksAsker = null;
      hooksNote = '';
      hooksPhase = select && select.value === 'codex' ? 'checking' : 'hidden';
      if (hooksPhase === 'checking') { vscode.postMessage({ type: 'codex-hooks-check', arrival: true }); }
      renderCodexHooks();
      updateFinalizeGate();
    }

    /** Adopt a host reply. One always arrives — including the do-nothing reply a
     *  declined sequential-mode confirm sends — so the locked button comes back. */
    function applyCodexHooks(msg) {
      if (hooksPhase === 'hidden') return;
      const asker = hooksAsker;
      hooksAsker = null;
      hooksNote = '';
      hooksRegistrationError = typeof msg.registrationError === 'string' ? msg.registrationError : '';
      if (msg.applicable === false) {
        // The daemon serves no hook block for this project, so there is no gate
        // to run: withdraw rather than hold Finish Setup against nothing.
        hooksPhase = 'hidden';
        hooksSnapshot = null;
        hooksError = '';
        renderCodexHooks();
        updateFinalizeGate();
        return;
      }
      const replyError = msg.error == null ? '' : String(msg.error);
      const reading = msg.hooks ? normalizeHooks(msg.hooks) : null;
      // A reply carrying neither a reading nor an error (a declined confirm)
      // leaves the last reply's error standing.
      if (replyError) { hooksError = replyError; }
      else if (reading) { hooksError = ''; }
      // "Check hooks now" that found the reading the box already showed, still
      // registered and unresolved, says so, with the time of its reply.
      if (asker === 'check' && reading && !replyError && hooksSnapshot
          && sameHooksReading(reading, hooksSnapshot)
          && reading.registered && !hooksResolved(reading)) {
        const checkedAt = new Date().toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit', second: '2-digit' });
        // The wizard's note under the count where "Check hooks now" found the same reading again
        hooksNote = 'No new approval on record (checked ' + checkedAt + ').';
      }
      if (reading) { hooksSnapshot = reading; }
      else if (!hooksSnapshot) { hooksSnapshot = normalizeHooks(null); }
      hooksPhase = 'loaded';
      renderCodexHooks();
      updateFinalizeGate();
    }

    /** Finish Setup is what the gate holds: the hooks decision is settled on the
     *  page it is shown on, and Step 1 proceeds unconditionally. */
    function updateFinalizeGate() {
      const btn = document.getElementById('submit2');
      if (!btn) return;
      btn.disabled = hooksPhase !== 'hidden' && !hooksResolved(hooksSnapshot);
    }

    const BUILD_UPON = ${JSON.stringify(BUILD_UPON_EXPLANATION).replace(/</g, "\\u003c")};

    function policySwitch(checked, ariaLabel, onChange) {
      return OPListRow.buildSwitch({
        checked: checked,
        ariaLabel: ariaLabel,
        title: BUILD_UPON,
        onChange: onChange,
      });
    }

    // ---- the page-2 import list ----------------------------------------
    //
    // Two sources, one list: the manifest rows the daemon holds, and the rows
    // this host has in flight ahead of them. Every row carries its key on the
    // element so a progress tick or a landing can find it without a re-render.
    // The two are separate key spaces — a pending row is keyed by what the
    // user picked, a landed row by what the manifest holds — and a duplicate
    // link can put both on screen at once, so each lookup says which.
    let importsState = { files: [], transcripts: [], pending: [] };
    const SOURCE_LABELS = { chatgpt: 'ChatGPT', claude: 'Claude' };

    function findPendingRow(key) {
      for (const row of document.querySelectorAll('#step2 [data-pending-key]')) {
        if (row.dataset.pendingKey === key) { return row; }
      }
      return null;
    }

    function findImportRow(key) {
      for (const row of document.querySelectorAll('#step2 [data-import-key]')) {
        if (row.dataset.importKey === key) { return row; }
      }
      return null;
    }

    function importRowShell(key) {
      const item = document.createElement('div');
      item.className = 'op-row';
      item.dataset.importKey = key;
      return item;
    }

    function removeButton(title, onClick) {
      const remove = document.createElement('button');
      remove.className = 'op-row-remove';
      remove.textContent = '✕';
      remove.title = title;
      remove.addEventListener('click', onClick);
      return remove;
    }

    /** A row still in flight: queued, copying (its own progress bar), or
     *  failed (its reason, and a dismiss). */
    function pendingRow(row) {
      const item = document.createElement('div');
      item.className = 'op-row';
      item.dataset.pendingKey = row.key;
      const toggleCell = document.createElement('div');
      toggleCell.className = 'op-row-toggle';
      // The stance rides the import when it starts; once the copy is running
      // the value has been sent, so the cell goes empty and keeps the grid.
      if (row.status === 'queued') {
        toggleCell.appendChild(policySwitch(row.build_policy === 'buildable', 'Build upon ' + row.key, (on) => {
          vscode.postMessage({ type: 'set_pending_policy', key: row.key, build_policy: on ? 'buildable' : 'do_not_build' });
        }));
      }
      item.appendChild(toggleCell);
      const main = document.createElement('div');
      main.className = 'op-row-main';
      const head = document.createElement('div');
      head.className = 'op-row-head';
      const status = document.createElement('span');
      status.className = 'op-row-status ' + (row.status === 'error' ? 'bad' : 'pending');
      status.textContent = row.status === 'error' ? '✗' : '…';
      head.appendChild(status);
      const title = document.createElement('span');
      title.className = 'op-row-title';
      if (row.kind === 'file') {
        const code = document.createElement('code');
        code.textContent = row.key;
        title.appendChild(code);
      } else {
        title.textContent = row.key;
      }
      title.title = row.key;
      head.appendChild(title);
      if (row.status === 'error') {
        head.appendChild(removeButton('Dismiss', () => {
          vscode.postMessage({ type: 'dismiss_pending', key: row.key });
        }));
      }
      main.appendChild(head);
      if (row.status === 'error' && row.error) {
        const detail = document.createElement('div');
        detail.className = 'op-row-error';
        detail.textContent = row.error;
        main.appendChild(detail);
      } else if (row.status === 'importing' && !(row.total > 0)) {
        // No count yet (a share link never has one): the indeterminate stripe.
        const bar = document.createElement('div');
        bar.className = 'op-row-progress';
        const fill = document.createElement('div');
        fill.className = 'op-row-progress-fill';
        bar.appendChild(fill);
        main.appendChild(bar);
      }
      item.appendChild(main);
      if (row.status === 'importing' && row.total > 0) {
        OPListRow.setFill(item, row.done || 0, row.total);
      }
      return item;
    }

    function importedFileRow(row) {
      const item = importRowShell(row.path);
      const toggleCell = document.createElement('div');
      toggleCell.className = 'op-row-toggle';
      toggleCell.appendChild(policySwitch(row.build_policy === 'buildable', 'Build upon ' + row.path, (on) => {
        vscode.postMessage({
          type: 'set_import_policy',
          kind: 'document',
          key: row.path,
          build_policy: on ? 'buildable' : 'do_not_build',
        });
      }));
      item.appendChild(toggleCell);
      const main = document.createElement('div');
      main.className = 'op-row-main';
      const head = document.createElement('div');
      head.className = 'op-row-head';
      const title = document.createElement('span');
      title.className = 'op-row-title';
      const code = document.createElement('code');
      code.textContent = row.path;
      code.title = row.path;
      title.appendChild(code);
      head.appendChild(title);
      head.appendChild(removeButton('Remove from project…', () => {
        vscode.postMessage({ type: 'remove_import', kind: 'document', key: row.path, label: row.path });
      }));
      main.appendChild(head);
      item.appendChild(main);
      return item;
    }

    function importedTranscriptRow(row) {
      const imported = row.status === 'imported';
      const label = imported && row.title ? row.title : row.share_url;
      const item = importRowShell(row.share_url);
      const toggleCell = document.createElement('div');
      toggleCell.className = 'op-row-toggle';
      // A failed or unsupported link never imported, so it carries no stance;
      // the empty cell keeps the grid.
      if (imported) {
        toggleCell.appendChild(policySwitch(row.build_policy === 'buildable', 'Build upon ' + label, (on) => {
          vscode.postMessage({
            type: 'set_import_policy',
            kind: 'transcript',
            key: row.share_url,
            build_policy: on ? 'buildable' : 'do_not_build',
          });
        }));
      }
      item.appendChild(toggleCell);
      const main = document.createElement('div');
      main.className = 'op-row-main';
      const head = document.createElement('div');
      head.className = 'op-row-head';
      const status = document.createElement('span');
      status.className = 'op-row-status ' + (imported ? 'ok' : 'bad');
      status.textContent = imported ? '✓' : '✗';
      head.appendChild(status);
      const title = document.createElement('span');
      title.className = 'op-row-title';
      title.textContent = label;
      title.title = row.share_url;
      head.appendChild(title);
      if (row.source && SOURCE_LABELS[row.source]) {
        const source = document.createElement('span');
        source.className = 'muted';
        source.textContent = SOURCE_LABELS[row.source];
        head.appendChild(source);
      }
      head.appendChild(removeButton(imported ? 'Remove from project…' : 'Dismiss', () => {
        vscode.postMessage({ type: 'remove_import', kind: 'transcript', key: row.share_url, label });
      }));
      main.appendChild(head);
      if (!imported && row.error) {
        const detail = document.createElement('div');
        detail.className = 'op-row-error';
        detail.textContent = row.error;
        main.appendChild(detail);
      }
      item.appendChild(main);
      return item;
    }

    function renderImports() {
      const files = document.getElementById('onboardList');
      const links = document.getElementById('shareLinkList');
      if (!files || !links) return;
      const pendingFiles = importsState.pending.filter((row) => row.kind === 'file');
      const pendingLinks = importsState.pending.filter((row) => row.kind === 'link');
      files.innerHTML = '';
      if (!importsState.files.length && !pendingFiles.length) {
        files.innerHTML = '<div class="op-row-empty">No files added yet.</div>';
      } else {
        const wrap = document.createElement('div');
        wrap.className = 'op-list';
        wrap.appendChild(OPListRow.buildCaption({ infoTitle: BUILD_UPON }));
        for (const row of importsState.files) { wrap.appendChild(importedFileRow(row)); }
        for (const row of pendingFiles) { wrap.appendChild(pendingRow(row)); }
        files.appendChild(wrap);
      }
      links.innerHTML = '';
      if (importsState.transcripts.length || pendingLinks.length) {
        const wrap = document.createElement('div');
        wrap.className = 'op-list';
        wrap.appendChild(OPListRow.buildCaption({ infoTitle: BUILD_UPON }));
        for (const row of importsState.transcripts) { wrap.appendChild(importedTranscriptRow(row)); }
        for (const row of pendingLinks) { wrap.appendChild(pendingRow(row)); }
        links.appendChild(wrap);
      }
    }

    function applyImports(payload) {
      if (!payload) return;
      importsState = {
        files: payload.files || [],
        transcripts: payload.transcripts || [],
        pending: payload.pending || [],
      };
      renderImports();
      if (payload.landed) {
        const row = findImportRow(payload.landed.key);
        if (row) { OPListRow.flash(row); }
      }
    }

    function applyImportProgress(msg) {
      const pending = importsState.pending.find((row) => row.key === msg.key);
      if (pending) { pending.done = msg.done; pending.total = msg.total; }
      const row = findPendingRow(msg.key);
      if (!row) return;
      // The first count replaces the indeterminate stripe with the fill.
      const stripe = row.querySelector('.op-row-progress');
      if (stripe) { stripe.remove(); }
      OPListRow.setFill(row, msg.done, msg.total);
    }

    function submitShareLink() {
      const input = document.getElementById('shareLinkInput');
      if (!input || !input.value.trim()) return;
      vscode.postMessage({ type: 'add_share_link', url: input.value });
      input.value = '';
    }

    // Put the stored Step-2 values into the fields. Never clobbers an edit in
    // flight: a field being edited, or dirty with a save still pending, keeps its
    // local value (the same rule the smart-field applies to live updates
    // elsewhere in the app).
    function applyProjectFields(fields) {
      if (!fields) { return; }
      if (typeof fields.research_question === 'string' && sfHandles.research_question) {
        sfHandles.research_question.setValueIfClean(fields.research_question);
      }
      if (typeof fields.conventions === 'string' && sfHandles.conventions) {
        sfHandles.conventions.setValueIfClean(fields.conventions);
      }
    }

    function mountSmartFields() {
      // Research question + conventions are TeX-render-on-blur smart-fields (the
      // same surface as the rest of the app); the greyed empty-state text is the
      // smart-field placeholder. Typing returns the "Assistant's draft" pill to its
      // placeholder state. Capability checkboxes wire their own badge-clear in
      // renderCapabilities (they are rendered dynamically).
      const specs = [
        { field: 'research_question', placeholder: 'The broad question this project takes on, plus any background worth including.' },
        { field: 'conventions', placeholder: ${JSON.stringify('$\\hbar = c = 1, \\quad (+,-,-,-)$')} }
      ];
      for (const spec of specs) {
        const el = document.querySelector('#step2 .sf-host[data-sf-field="' + spec.field + '"]');
        if (!el || !window.OPSmartField) continue;
        sfHandles[spec.field] = OPSmartField.mount(el, {
          fieldId: 'wizard:' + spec.field,
          value: '',
          kind: 'tex',
          multiline: true,
          revision: null,
          label: spec.field,
          placeholder: spec.placeholder,
          debounceMs: 1000
        });
      }
    }

    function wireEditorAdd() {
      // "+ Add" creates an empty entity the user fills in place (the same flow as
      // the dashboard): a draft target opened expanded, or a blank guidance entry.
      const addT = document.getElementById('addTarget');
      if (addT) addT.addEventListener('click', () => vscode.postMessage({ type: 'target-create' }));
      const addG = document.getElementById('addGuidance');
      if (addG) addG.addEventListener('click', () => vscode.postMessage({ type: 'guidance-add' }));
    }

    // Host capability rows and fast persisted enabled values travel on
    // separate messages.  A fast refresh therefore never erases a retained
    // host catalog, and a slow refresh never overwrites a setting just saved.
    let capabilityRows = [];
    let capabilityEnabled = {};
    let hostCapabilityState = { current: false, loading: true, stale: false, disconnected: false };
    let capabilityGeneration = null;

    // The daemon reports the project's skills as recomposing on its readiness
    // skills row; the host capability report is a different subsystem and
    // says nothing about it. The wizard borrows this one status line to show
    // the refresh, through renderCapabilityStatus's message override, and
    // leaves hostCapabilityState alone.
    let skillsRecomposing = false;

    function recomposingStatus() {
      return skillsRecomposing ? 'Refreshing capability availability…' : '';
    }

    function renderCapabilityStatus(message) {
      const status = document.getElementById('capStatus');
      if (!status) return;
      if (message) { status.textContent = message; return; }
      if (hostCapabilityState.disconnected) {
        status.textContent = 'Capability availability is unavailable while the engine is disconnected.';
      } else if (hostCapabilityState.loading && capabilityRows.length) {
        status.textContent = 'Refreshing capability availability…';
      } else if (hostCapabilityState.loading) {
        status.textContent = 'Checking capability availability…';
      } else if (hostCapabilityState.stale) {
        status.textContent = 'Refreshing capability availability…';
      } else {
        status.textContent = '';
      }
    }

    /** Toggles the user has clicked but the daemon has not confirmed back yet.
     *  The checkbox shows the click at once; this holds that value against a
     *  repaint carrying the pre-click state, until a payload agrees with it or
     *  the write is reported failed. */
    let pendingCapability = {};

    function capabilityChecked(cap) {
      if (Object.prototype.hasOwnProperty.call(pendingCapability, cap.id)) {
        return pendingCapability[cap.id] === true;
      }
      return Object.prototype.hasOwnProperty.call(capabilityEnabled, cap.id)
        ? capabilityEnabled[cap.id] === true
        : !!cap.enabled;
    }

    /** Retire optimistic values the incoming payload already agrees with. */
    function reconcileCapability(id, serverValue) {
      if (typeof serverValue !== 'boolean') { return; }
      if (Object.prototype.hasOwnProperty.call(pendingCapability, id)
        && pendingCapability[id] === serverValue) {
        delete pendingCapability[id];
      }
    }

    function applyCapabilitySettings(enabled) {
      capabilityEnabled = enabled || {};
      Object.keys(pendingCapability).forEach(function (id) {
        reconcileCapability(id, capabilityEnabled[id]);
      });
      if (capabilityRows.length) renderCapabilities();
    }

    function applyHostCapabilities(message) {
      hostCapabilityState = {
        current: message.hostCurrent === true,
        loading: message.hostLoading === true,
        stale: message.hostStale === true,
        disconnected: message.hostDisconnected === true
      };
      const generation = typeof message.hostConnectionGeneration === 'string'
        ? message.hostConnectionGeneration
        : null;
      // Omitted rows may be retained only for a stale result from the same
      // connection generation.  A non-stale non-current publication means a
      // generation/scope transition with no last-good catalog, so old rows must
      // not accidentally explain or authorize the new context.
      const retainStaleRows = hostCapabilityState.stale
        && generation !== null
        && generation === capabilityGeneration;
      if (hostCapabilityState.disconnected || (!hostCapabilityState.current && !hostCapabilityState.stale)) {
        capabilityRows = [];
        capabilityGeneration = null;
      } else if (Array.isArray(message.capabilities)) {
        capabilityRows = message.capabilities;
        capabilityGeneration = generation;
      } else if (!retainStaleRows) {
        capabilityRows = [];
        capabilityGeneration = null;
      }
      capabilityRows.forEach(function (cap) {
        reconcileCapability(cap.id, cap.enabled === true);
      });
      if (typeof message.skillsRecomposing === 'boolean') {
        skillsRecomposing = message.skillsRecomposing;
      }
      renderCapabilities();
      renderCapabilityStatus(message.message || recomposingStatus());
    }

    function renderCapabilities() {
      const host = document.getElementById('capList');
      if (!host) return;
      host.innerHTML = '';
      if (!capabilityRows.length) {
        if (!hostCapabilityState.loading && !hostCapabilityState.disconnected) {
          host.innerHTML = '<span class="muted">Capability catalog has not arrived yet.</span>';
        }
        return;
      }
      for (const cap of capabilityRows) {
        const available = cap.available !== false;
        const row = document.createElement('div');
        row.className = available ? 'capability-row' : 'capability-row cap-unavailable';
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.dataset.cap = cap.id;
        box.id = 'cap_' + cap.id;
        box.checked = capabilityChecked(cap);
        // Only a capability this machine cannot run is unswitchable. A host
        // report that is merely refreshing says nothing about whether the user
        // may choose — the choice is a config value the daemon owns, and it
        // answers in milliseconds.
        box.disabled = !available;
        // Live per-capability write: one path per toggle, never the whole map
        // (a whole-capabilities patch is refused, and a partial one would wipe
        // the siblings it omits).
        box.addEventListener('change', () => {
          pendingCapability[cap.id] = box.checked;
          vscode.postMessage({
            type: 'set-capability', capabilityId: cap.id, enabled: box.checked
          });
        });
        const label = document.createElement('label');
        label.setAttribute('for', box.id);
        label.textContent = cap.label || cap.id;
        // The hint adapts to state: when available, what the capability does; when
        // host-screened out, why it is unavailable. It rides on both the name and an
        // (i) cue so a hover anywhere on the row surfaces it.
        const tip = available
          ? (cap.description || '')
          : (cap.reason || 'Unavailable on this machine.');
        if (tip) label.title = tip;
        row.appendChild(box);
        row.appendChild(label);
        if (tip) {
          const info = document.createElement('span');
          info.className = 'cap-info';
          info.textContent = 'i';
          info.title = tip;
          info.setAttribute('aria-label', tip);
          row.appendChild(info);
        }
        host.appendChild(row);
      }
    }

    function esc(value) {
      return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
        return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch];
      });
    }
    ${HUMANIZE_LABEL_SCRIPT}
    function cssEscape(value) { return String(value).replace(/["\\\\]/g, '\\\\$&'); }
    function editingNow() { return Boolean(window.OPSmartField && OPSmartField.isEditing()); }
    // Smart-fields cover their own edits; a native text input (the artifact
    // reference box) holds uncommitted text an entities repaint would drop.
    function entitiesHoldText() {
      const el = document.activeElement;
      if (!el || !el.matches || !el.matches('input[type="text"], textarea')) { return false; }
      const board = document.getElementById('targetBoard');
      const guidance = document.getElementById('guidanceEntries');
      return Boolean((board && board.contains(el)) || (guidance && guidance.contains(el)));
    }
    let entitiesDirty = false;

    /** Update the live entity sets + one-shot focus/expand hints. Painting is
     *  separate so an SSE refresh can stash fresh data without clobbering an edit. */
    function setEntities(entities, opts) {
      if (entities) {
        entityState = { targets: entities.targets || [], guidance: entities.guidance || [], guidanceErrors: entities.guidanceErrors || [], nodeOptions: entities.nodeOptions || [], targetOptions: entities.targetOptions || [] };
        // The host has answered for these cards, so its errors are the ones
        // that stand; a local pre-clear only lives until its write comes back.
        (entityState.targets || []).forEach(function (c) { delete localTargetErrors[c.id]; });
      }
      opts = opts || {};
      if (opts.expandId) {
        expanded[opts.expandId] = true;
        focusTargetField = 'target:' + opts.expandId + ':label';
      }
      if (opts.focusGuidanceId != null) { focusGuidanceId = opts.focusGuidanceId; }
    }

    function renderEntities() {
      renderTargetBoard();
      renderGuidance();
    }

    // ---- Target editor (the dashboard card, minus board-only chrome) ----------

    function targetById(id) { return (entityState.targets || []).filter(function (c) { return c.id === id; })[0]; }

    // The by-the-button error a card shows is the error field on its card
    // model, rendered at template time. This holds the pre-clear a button press
    // makes while its write is still in flight; the adopt step in setEntities
    // drops it once the host answers for that card.
    function setLocalTargetError(id, msg) { localTargetErrors[id] = msg; renderTargetBoard(); }
    function targetErrorFor(c) {
      return Object.prototype.hasOwnProperty.call(localTargetErrors, c.id)
        ? localTargetErrors[c.id]
        : (c.error || '');
    }
    function fieldSpec(field) { return TARGET_FIELDS.filter(function (f) { return f.field === field; })[0]; }

    function targetFieldValue(c, field) {
      if (field === 'label') return c.label || '';
      if (field === 'deliverables') return (c.deliverables || []).join('\\n');
      if (field === 'suggested_stages') return (c.suggestedStages || []).join('\\n');
      if (field === 'suggested_nodes') return (c.suggestedNodes || []).join('\\n');
      if (field === 'dependencies') return (c.dependencyLabels || []).join('\\n');
      if (field === 'one_off_instructions') return (c.oneOffInstructions || []).join('\\n');
      return '';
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

    function targetLifecycle(c) {
      // Bootstrap surface: accept an agent-proposed draft (ready + focus it), or
      // step a ready target back to draft. The fuller lifecycle (blocked/completed/
      // reopen) lives on the dashboard.
      if (c.state === 'draft') return '<button class="secondary" data-transition="ready">Accept</button>';
      if (c.state === 'ready') return '<button class="secondary" data-transition="draft">Demote to draft</button>';
      return '';
    }

    function targetDetail(c) {
      const primary = TARGET_FIELDS.filter(function (f) { return f.primary; });
      const labelMount = fieldMount(c, primary[0]);
      const restPrimary = primary.slice(1).map(function (f) { return f.field === 'suggested_stages' ? stagesWidget(c) : fieldMount(c, f); }).join('');
      const typeSel = '<label>Type</label><select data-edit-type>' +
        TARGET_TYPES.map(function (t) { return '<option value="' + t + '"' + (c.type === t ? ' selected' : '') + '>' + t + '</option>'; }).join('') + '</select>';
      const more = moreOpen[c.id];
      const moreDetail = more
        ? '<div class="more-detail">' + nodePicker(c) + depPicker(c) + artifactPicker(c) +
            '<label class="muted" style="margin-top:8px"><input type="checkbox" data-edit-makeplan' + (c.makePlan ? ' checked' : '') + ' /> Make a plan if none present</label>' +
          '</div>'
        : '';
      return labelMount + typeSel + restPrimary +
        '<div class="more-toggle" data-more>' + (more ? '▾ Fewer fields' : '▸ More fields (dependencies, suggested nodes…)') + '</div>' +
        moreDetail +
        '<div class="actions">' + targetLifecycle(c) + '<button class="secondary" data-act="delete">Delete…</button>' +
          '<span class="target-error" data-target-error="' + esc(c.id) + '">' + esc(targetErrorFor(c)) + '</span></div>';
    }

    // Suggested nodes: pick from existing graph-node labels; chosen render as
    // removable, deep-linking chips.
    function nodePicker(c) {
      const chosen = c.suggestedNodes || [];
      const opts = (entityState.nodeOptions || []).filter(function (n) { return chosen.indexOf(n) < 0; });
      const select = opts.length
        ? '<select class="op-add" data-add-field="suggested_nodes"><option value="">+ add node…</option>' + opts.map(function (n) { return '<option value="' + esc(n) + '">' + esc(n) + '</option>'; }).join('') + '</select>'
        : '<span class="muted">' + (chosen.length ? 'Every graph node is already suggested.' : 'No graph nodes yet — suggestions unlock as the graph grows.') + '</span>';
      const chips = chosen.length
        ? '<div class="op-chips">' + chosen.map(function (n) {
            return '<span class="op-chip">' + esc(humanize(n)) +
              '<button class="op-x" data-remove-field="suggested_nodes" data-remove-value="' + esc(n) + '" title="Remove">×</button></span>';
          }).join('') + '</div>'
        : '';
      return '<label>Suggested nodes</label><div class="op-picker">' + select + chips + '</div>';
    }

    // Dependencies: pick from the other targets (label shown and stored — the
    // backend resolves dependencies by label); chips mark a label that no longer
    // resolves to a known target.
    function depPicker(c) {
      const chosenLabels = c.dependencyLabels || [];
      const targets = (entityState.targetOptions || []).filter(function (t) { return t.id !== c.id; });
      const opts = targets.filter(function (t) { return chosenLabels.indexOf(t.label) < 0; });
      const select = opts.length
        ? '<select class="op-add" data-add-field="dependencies"><option value="">+ add dependency…</option>' + opts.map(function (t) { return '<option value="' + esc(t.label) + '">' + esc(t.label) + '</option>'; }).join('') + '</select>'
        : '<span class="muted">' + (targets.length ? 'Every other target is already a dependency.' : 'No other targets to depend on yet.') + '</span>';
      const knownLabels = {};
      targets.forEach(function (t) { knownLabels[t.label] = true; });
      const chips = chosenLabels.length
        ? '<div class="op-chips">' + chosenLabels.map(function (label) {
            const known = Object.prototype.hasOwnProperty.call(knownLabels, label);
            return '<span class="op-chip' + (known ? '' : ' unknown') + '" title="' + esc(label) + (known ? '' : ' — unknown target') + '">' + (known ? '' : '? ') + esc(label) +
              '<button class="op-x" data-remove-field="dependencies" data-remove-value="' + esc(label) + '" title="Remove">×</button></span>';
          }).join('') + '</div>'
        : '';
      return '<label>Dependencies</label><div class="op-picker">' + select + chips + '</div>';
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

    function chosenFor(c, field) {
      if (!c) return [];
      return (field === 'dependencies' ? (c.dependencyLabels || []) : field === 'suggested_artifacts' ? (c.suggestedArtifacts || []) : (c.suggestedNodes || [])).slice();
    }

    function targetCardHtml(c) {
      const open = expanded[c.id];
      const collapsed = '<div class="collapsed-row">' +
        '<span class="label" title="' + esc(c.label) + '">' + esc(c.label) + '</span>' +
        '<span class="pill type-' + esc(c.type) + '" title="' + esc(TYPE_HOVERS[c.type] || '') + '">' + esc(c.type) + '</span>' +
        '<span class="pill state-' + esc(c.state) + '" title="' + esc(STATE_HOVERS[c.state] || '') + '">' + esc(c.state) + '</span>' +
        '<button class="expand-toggle" data-act="toggle">' + (open ? '▾' : '▸') + '</button>' +
      '</div>';
      const detail = '<div class="detail">' + (open ? targetDetail(c) : '') + '</div>';
      return '<div class="target-card' + (open ? ' open' : '') + '" data-id="' + esc(c.id) + '" data-state="' + esc(c.state) + '">' +
        '<div class="accent"></div><div class="body">' + collapsed + detail + '</div></div>';
    }

    function renderTargetBoard() {
      const host = document.getElementById('targetBoard');
      if (!host) return;
      const list = entityState.targets || [];
      if (!list.length) {
        host.innerHTML = '<div class="editor-empty">No targets yet — targets are the objectives you set for OpenPhysics. Add your own, or let the assistant propose them based on your discussion.</div>';
        return;
      }
      host.innerHTML = list.map(targetCardHtml).join('');
      mountTargetFields();
      wireTargetCards();
    }

    function mountTargetFields() {
      document.querySelectorAll('#targetBoard [data-sf-mount]').forEach(function (el) {
        const fieldId = el.getAttribute('data-sf-id');
        const parts = fieldId.split(':');
        const field = parts[parts.length - 1];
        const id = parts.slice(1, -1).join(':');
        const spec = fieldSpec(field);
        const c = targetById(id);
        if (!spec || !c) return;
        const handle = OPSmartField.mount(el, {
          fieldId: fieldId, value: targetFieldValue(c, field), kind: spec.kind,
          multiline: spec.multiline, label: spec.label, placeholder: spec.placeholder,
          revision: null, debounceMs: 1200
        });
        if (focusTargetField === fieldId) { focusTargetField = null; handle.focus(); }
      });
      // Per-Stage TeX smart-fields (fieldId stage:<targetId>:<index>); the blank
      // trailing row mounts an empty field that becomes a new Stage when edited.
      document.querySelectorAll('#targetBoard [data-stage-mount]').forEach(function (el) {
        const id = el.getAttribute('data-stage-id');
        const index = Number(el.getAttribute('data-stage-index'));
        const c = targetById(id);
        const rows = (c && c.stageRows) || [];
        const text = index < rows.length ? rows[index] : '';
        OPSmartField.mount(el, {
          fieldId: 'stage:' + id + ':' + index, value: text, kind: 'tex',
          multiline: false, label: 'Stage', placeholder: '+ add stage', revision: null, debounceMs: 1200
        });
      });
    }

    function wireTargetCards() {
      document.querySelectorAll('#targetBoard .target-card').forEach(function (card) {
        const id = card.getAttribute('data-id');
        const toggleCard = function () { expanded[id] = !expanded[id]; renderTargetBoard(); };
        const toggle = card.querySelector('[data-act="toggle"]');
        if (toggle) toggle.onclick = toggleCard;
        const cardHead = card.querySelector('.collapsed-row');
        if (cardHead) {
          cardHead.style.cursor = 'pointer';
          cardHead.onclick = function (e) {
            // Whole-header click expands/collapses, except on interactive controls.
            if (e.target.closest('input, button, select, textarea, a, label, [data-grip]')) { return; }
            toggleCard();
          };
        }
        const more = card.querySelector('[data-more]');
        if (more) more.onclick = function () { moreOpen[id] = !moreOpen[id]; renderTargetBoard(); };
        const del = card.querySelector('[data-act="delete"]');
        if (del) del.onclick = function () { const c = targetById(id); vscode.postMessage({ type: 'target-delete', targetId: id, label: c ? c.label : id }); };
        const typeSel = card.querySelector('[data-edit-type]');
        if (typeSel) typeSel.onchange = function () { vscode.postMessage({ type: 'target-update', targetId: id, payload: { type: typeSel.value } }); };
        const makePlan = card.querySelector('[data-edit-makeplan]');
        if (makePlan) makePlan.onchange = function () { vscode.postMessage({ type: 'target-update', targetId: id, payload: { make_plan_if_none_present: makePlan.checked } }); };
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
        card.querySelectorAll('[data-add-field]').forEach(function (sel) {
          sel.onchange = function () {
            const value = sel.value;
            if (!value) return;
            const field = sel.getAttribute('data-add-field');
            const values = chosenFor(targetById(id), field);
            if (values.indexOf(value) < 0) values.push(value);
            vscode.postMessage({ type: 'target-list-save', targetId: id, field: field, values: values });
          };
        });
        card.querySelectorAll('[data-remove-field]').forEach(function (b) {
          b.onclick = function () {
            const field = b.getAttribute('data-remove-field');
            const value = b.getAttribute('data-remove-value');
            const values = chosenFor(targetById(id), field).filter(function (v) { return v !== value; });
            vscode.postMessage({ type: 'target-list-save', targetId: id, field: field, values: values });
          };
        });
        card.querySelectorAll('[data-pick-artifacts]').forEach(function (b) {
          b.onclick = function () {
            vscode.postMessage({ type: 'target-artifact-pick', targetId: id, current: chosenFor(targetById(id), 'suggested_artifacts') });
          };
        });
        card.querySelectorAll('[data-artifact-text]').forEach(function (input) {
          function commit() {
            const value = (input.value || '').trim();
            if (!value) return;
            const values = chosenFor(targetById(id), 'suggested_artifacts');
            if (values.indexOf(value) < 0) values.push(value);
            input.value = '';
            vscode.postMessage({ type: 'target-list-save', targetId: id, field: 'suggested_artifacts', values: values });
          }
          input.onkeydown = function (e) { if (e.key === 'Enter') { e.preventDefault(); commit(); } };
          const addBtn = input.parentElement ? input.parentElement.querySelector('[data-add-artifact-text]') : null;
          if (addBtn) addBtn.onclick = commit;
        });
      });
    }

    // ---- Guidance editor (the standalone Project Guidance panel) ---------------

    function guidanceById(id) { return (entityState.guidance || []).filter(function (e) { return e.id === id; })[0]; }
    function isLesson(e) { return !e.enabled && e.author_kind === 'agent'; }

    function renderGuidance() {
      const host = document.getElementById('guidanceEntries');
      if (!host) return;
      const list = entityState.guidance || [];
      host.innerHTML = list.map(function (e) {
        return '<div class="entry' + (isLesson(e) ? ' lesson' : '') + '" data-gid="' + esc(e.id) + '">' +
          (isLesson(e) ? '<div class="lesson-banner">Agent-proposed lesson — edit and <b>enable</b> to keep it, or delete it.</div>' : '') +
          '<div class="entry-head">' +
            '<label><input type="checkbox" data-gact="enabled"' + (e.enabled ? ' checked' : '') + ' /> Enabled</label>' +
            '<span class="grow"></span>' +
            '<button class="iconbtn" data-gact="up" title="Move up">▲</button>' +
            '<button class="iconbtn" data-gact="down" title="Move down">▼</button>' +
            '<button class="iconbtn" data-gact="delete" title="Delete entry">Delete</button>' +
          '</div>' +
          '<div class="fld"><div class="fld-label">Title</div><div data-sf-mount data-sf-id="guidance:' + esc(e.id) + ':title"></div></div>' +
          '<div class="fld"><div class="fld-label">Content</div><div data-sf-mount data-sf-id="guidance:' + esc(e.id) + ':content"></div></div>' +
        '</div>';
      }).join('') || '<div class="editor-empty">No guidance yet — standing instructions the agents follow (rules, preferences). Add your own, or let the assistant propose them based on your discussion.</div>';
      mountGuidanceFields();
      // A field whose save was refused keeps what was typed, and its error.
      (entityState.guidanceErrors || []).forEach(function (refused) {
        OPSmartField.applyMessage({ type: 'smartfield:error', fieldId: refused.fieldId, message: refused.message });
      });
      wireGuidanceEntries();
      if (focusGuidanceId) {
        const el = document.querySelector('[data-gid="' + cssEscape(focusGuidanceId) + '"]');
        if (el) { el.scrollIntoView({ block: 'center' }); el.classList.add('op-flash'); el.addEventListener('animationend', function () { el.classList.remove('op-flash'); }, { once: true }); }
        focusGuidanceId = null;
      }
    }

    function mountGuidanceFields() {
      document.querySelectorAll('#guidanceEntries [data-sf-mount]').forEach(function (el) {
        const fieldId = el.getAttribute('data-sf-id');
        const parts = fieldId.split(':');
        const field = parts[parts.length - 1];
        const id = parts.slice(1, -1).join(':');
        const e = guidanceById(id);
        if (!e) return;
        const handle = OPSmartField.mount(el, {
          fieldId: fieldId, value: String(e[field] == null ? '' : e[field]),
          // Guidance carries physics (conventions, notation) — title and content
          // both render TeX on blur like every other prose surface.
          kind: 'tex', multiline: field === 'content', revision: null,
          label: field, debounceMs: 1000,
          placeholder: field === 'title' ? 'Short title' : 'Guidance the agents should follow'
        });
        if (focusGuidanceId === id && field === 'content') { handle.focus(); }
      });
    }

    function wireGuidanceEntries() {
      document.querySelectorAll('#guidanceEntries .entry').forEach(function (entry) {
        const id = entry.getAttribute('data-gid');
        entry.querySelectorAll('[data-gact]').forEach(function (btn) {
          btn.onclick = function () {
            const act = btn.getAttribute('data-gact');
            if (act === 'enabled') { vscode.postMessage({ type: 'guidance-toggle', id: id, enabled: btn.checked }); }
            else if (act === 'up') { vscode.postMessage({ type: 'guidance-move', id: id, dir: 'up' }); }
            else if (act === 'down') { vscode.postMessage({ type: 'guidance-move', id: id, dir: 'down' }); }
            else if (act === 'delete') { vscode.postMessage({ type: 'guidance-delete', id: id }); }
          };
        });
      });
    }

    function renderErrors(prefix, issues, detail) {
      const container = document.getElementById('errors' + prefix);
      if (!container) return;
      container.innerHTML = '';
      for (const issue of issues || []) {
        const div = document.createElement('div');
        // An underscore-prefixed field marks a failure with no form field
        // behind it: the panel's own _transport marker, and the daemon's
        // operation failures _provider_setup and _compose. Those messages read
        // as sentences and take no prefix.
        const named = issue.field && !String(issue.field).startsWith('_');
        div.textContent = (named ? issue.field + ': ' : '') + issue.message;
        container.appendChild(div);
      }
      if (detail) {
        const small = document.createElement('div');
        small.className = 'error-detail';
        small.textContent = detail;
        container.appendChild(small);
      }
    }

    document.getElementById('submit1').addEventListener('click', () => {
      renderErrors('1', []);
      vscode.postMessage({ type: 'submit_step1', draft: collectStep1(), consent: collectConsent() });
    });
    document.getElementById('submit2').addEventListener('click', () => {
      renderErrors('2', []);
      vscode.postMessage({ type: 'submit_step2' });
    });
    document.getElementById('back2').addEventListener('click', () => {
      renderErrors('2', []);
      vscode.postMessage({ type: 'back' });
    });
    document.getElementById('pickFiles').addEventListener('click', () => {
      vscode.postMessage({ type: 'pick_files' });
    });
    document.getElementById('pickFolder').addEventListener('click', () => {
      vscode.postMessage({ type: 'pick_folder' });
    });
    document.getElementById('addShareLink').addEventListener('click', submitShareLink);
    document.getElementById('shareLinkInput').addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        submitShareLink();
      }
    });
    document.querySelectorAll('[data-copy-cmd]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const code = btn.previousElementSibling;
        vscode.postMessage({ type: 'copy-text', text: code ? code.textContent : '' });
        const prev = btn.textContent;
        btn.textContent = '✓';
        setTimeout(() => { btn.textContent = prev; }, 1000);
      });
    });
    mountSmartFields();
    wireEditorAdd();
    // Flush a repaint the text-input guard deferred; delayed past the click
    // that caused the blur so the rebuilt DOM never eats that click's target.
    ['targetBoard', 'guidanceEntries'].forEach(function (id) {
      const host = document.getElementById(id);
      if (!host) return;
      host.addEventListener('focusout', function () {
        setTimeout(function () {
          if (entitiesDirty && !editingNow() && !entitiesHoldText()) { entitiesDirty = false; renderEntities(); }
        }, 150);
      });
    });

    window.addEventListener('message', (event) => {
      const msg = event.data;
      if (!msg) return;
      if (window.OPSmartField && OPSmartField.applyMessage(msg)) return;
      if (msg.type === 'codex_hooks') { applyCodexHooks(msg); return; }
      if (msg.wizardCommand) { const wc = document.getElementById('wizCmd'); if (wc) { wc.textContent = msg.wizardCommand; } }
      if (msg.newUserCommand) { const nc = document.getElementById('newUserCmd'); if (nc) { nc.textContent = msg.newUserCommand; } }
      if (msg.type === 'hydrate') {
        hydrateStep1(msg.draft);
        // The gate lives on Step 2; a cold open there resolves it now, and an
        // open on Step 1 leaves it until that step is reached.
        if ((msg.step || 1) === 2) { syncCodexHooks(); }
        hydrateConsent(msg.consent);
        if (msg.capabilityEnabled !== undefined) applyCapabilitySettings(msg.capabilityEnabled);
        if (msg.entities !== undefined) {
          setEntities(msg.entities);
          renderEntities();
        }
        applyImports(msg.imports);
        showStep(msg.step || 1);
        if (msg.projectFields !== undefined) applyProjectFields(msg.projectFields);
      } else if (msg.type === 'imports') {
        applyImports(msg);
      } else if (msg.type === 'import_progress') {
        applyImportProgress(msg);
      } else if (msg.type === 'back_to_step1') {
        hydrateStep1(msg.draft);
        hydrateConsent(msg.consent);
        showStep(1);
      } else if (msg.type === 'step1_pending') {
        resetLoading();
        showStep('loading');
      } else if (msg.type === 'step1_progress') {
        renderInitProgress(msg.stage);
      } else if (msg.type === 'step1_recovering') {
        document.getElementById('loadingBanner').hidden = false;
        showStep('loading');
      } else if (msg.type === 'step1_error') {
        showStep(1);
        renderErrors('1', msg.errors || [], msg.detail);
      } else if (msg.type === 'step2_open') {
        // Every arrival on Step 2 re-reads, so a user who went Back and came
        // round again sees the hooks as they stand now, not as they were.
        syncCodexHooks();
        if (msg.capabilityEnabled !== undefined) applyCapabilitySettings(msg.capabilityEnabled);
        if (msg.entities !== undefined) {
          setEntities(msg.entities);
          renderEntities();
        }
        applyImports(msg.imports);
        showStep(2);
        if (msg.projectFields !== undefined) applyProjectFields(msg.projectFields);
        renderErrors('2', []);
      } else if (msg.type === 'project_fields') {
        // A live config change (the Assistant writing a field, or the user
        // editing it elsewhere). applyProjectFields routes through
        // setValueIfClean, so a field being edited here keeps its value.
        applyProjectFields(msg.projectFields);
      } else if (msg.type === 'capability-settings') {
        applyCapabilitySettings(msg.capabilityEnabled);
      } else if (msg.type === 'capability-write-failed') {
        // The write did not land, so the click never became a value. Drop it
        // and repaint from the last state the daemon confirmed.
        delete pendingCapability[msg.capabilityId];
        renderCapabilities();
      } else if (msg.type === 'host-loading' || msg.type === 'host-result'
        || msg.type === 'host-error' || msg.type === 'host-disconnected') {
        applyHostCapabilities(msg);
      } else if (msg.type === 'entities') {
        // A live target/guidance change. Stash the fresh data, but never repaint
        // over an in-flight edit (smart-field or native text input) — the
        // focusout flush below paints it.
        setEntities(msg.entities, { expandId: msg.expandId, focusGuidanceId: msg.focusGuidanceId });
        if (editingNow() || entitiesHoldText()) { entitiesDirty = true; }
        else { entitiesDirty = false; renderEntities(); }
      } else if (msg.type === 'step2_progress') {
        renderInitProgress(msg.stage, 2);
      } else if (msg.type === 'step2_error') {
        document.getElementById('status2').textContent = '';
        renderErrors('2', msg.errors || []);
      } else if (msg.type === 'step2_committed') {
        document.getElementById('status2').textContent = 'Project ready.';
      }
    });
    vscode.postMessage({ type: 'ready' });
  </script>
</body>
</html>`;
  }
}
