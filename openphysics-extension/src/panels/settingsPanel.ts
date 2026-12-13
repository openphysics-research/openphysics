import * as vscode from "vscode";
import { AGENT_NODE_EDITS_HELP, AGENT_FLAG_CLEARING_HELP, FLAG_REPAIR_HELP } from "../flagView";
import { BackendClient } from "../backendClient";
import {
  confirmFlagClearingRise,
  flagClearingResetEffect,
  FULL_AUTO_CONFIRMATION,
  isFlagClearingPath,
  readFlagClearingWorkflow,
  showFlagClearingSweepNotice,
} from "./flagClearingConfirmation";
import type { HostStateMutationDependencies } from "../extensionCore";
import { confirmSetupAction, showProviderSwitchSetup } from "../providerSetupResult";
import { settingNameOf, stagedSettingEntries, stagedSettingHome } from "../stagedSettings";
import { formatError } from "../state";
import { INLINE_MARKDOWN_STYLE } from "../webview/graph/tex";
import type { ExtensionSnapshot, ProviderCapabilitiesResponse } from "../types";
import type { Provider } from "../generated/vocab";
import { baseStyles, nonce, webviewDistRoot, webviewVendorRoot } from "./shared";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import {
  KNOWLEDGE_SOURCE_STRICTNESS_MEMBERS,
  PROVIDER_MEMBERS,
  READINESS_STATUS_MEMBERS,
  ReadinessStatus,
  VERDICT_MEMBERS,
} from "../generated/vocab";
import { ASSISTANT_ORCHESTRATOR_MEMBERS, PROVIDER_LABELS } from "../vocabLabels";
import { resolveStagedSettings } from "./stagedSettingResolve";
import { isRecord } from "./_workflowShared";
import {
  smartFieldKatexAssets,
  SmartFieldKatexAssets,
  smartFieldScriptUri,
} from "./smartField";
import {
  CAPABILITIES,
  CapabilityAvailability,
  capabilityAvailability,
  childrenFromReport,
  FieldSpec,
  FieldType,
  environmentFromReport,
  identityFromReport,
  IDENTITY_WRITE_SCOPES,
  OPERATING_MODES,
  overridesFromReport,
} from "../settingsCapabilities";

type ClientProvider = () => Promise<BackendClient | undefined>;

type SettingsHostState = ExtensionSnapshot["host"];

const EMPTY_HOST_STATE: SettingsHostState = {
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
 * The panel deliberately has a no-host default while the extension shell is
 * being assembled.  This is a neutral state, never a fallback to direct slow
 * HTTP calls: host readiness/capabilities enter only through the coordinator
 * dependency and its publication method below.
 */
const NO_HOST_DEPENDENCIES: HostStateMutationDependencies = {
  hostStateProvider: () => EMPTY_HOST_STATE,
  ensureHostState: async () => undefined,
  rescanHostState: async () => undefined,
  invalidateHostState: () => undefined,
  scheduleHostState: () => undefined,
};

type HostMutationScope = "host" | "readiness";

/**
 * Mirror BackendService._host_report_invalidation_scope_for_config_path for the
 * Settings write paths.  This stays deliberately concrete: a Settings write
 * gets a local coordinator refresh only when the backend says that it changes
 * host-report inputs.  SSE remains the cross-process fallback, never the only
 * way the local view converges after its own successful write.
 */
function hostMutationScope(path: unknown): HostMutationScope | undefined {
  const dotted = String(path)
    .split(".")
    .map(part => part.trim())
    .filter(Boolean)
    .join(".");
  const top = dotted.split(".", 1)[0];
  if (top === "provider" || top === "capabilities" || dotted === "wizard_active") {
    return "host";
  }
  if (
    top === "staff"
    || top === "integration"
    || top === "digester"
    || dotted === "workflow.auto_flag_clearing"
    || dotted === "workflow.full_auto"
    || dotted === "workflow.labels_locked"
    || dotted === "workflow.knowledge_source_strictness"
  ) {
    return "readiness";
  }
  return undefined;
}

/**
 * How many agent-proposed lessons are waiting for the user's approval — the
 * set the guidance panel lists and the attention inbox cards. A read failure
 * counts as none: the confirm prompt is the point, the tally is context.
 */
export async function pendingLessonCount(client: BackendClient): Promise<number> {
  try {
    const guidance = await client.projectGuidance();
    return (guidance?.entries ?? []).filter(
      entry => entry.author_kind === "agent" && !entry.enabled,
    ).length;
  } catch {
    return 0;
  }
}

/**
 * The unified Settings webview.
 *
 * A video-game-style grouped panel over the 3-layer config cascade and the
 * scoped config-patch endpoint: a left group rail and a right panel for the
 * selected group. Every row always shows the **effective (applied)** value plus a
 * provenance badge (`·default/·user/·project`) — there is no scope *mode*, so the
 * displayed value never depends on a toggle.
 *
 * Scope is an edit target expressed **per row, never as a global mode**:
 * - editing a value inline changes it for **this project** (the badge flips to
 *   `·project`, confirming where it landed); a `⟲` clears that project override;
 * - reaching the **user-global** layer is explicit and contextual via the row's
 *   **expand → layer stack** (`default → user → project`), where the
 *   currently-applied layer stays **highlighted** so the applied value is never
 *   ambiguous, and the user / project layers are individually editable + clearable.
 *
 * The sections are Staffing, Workflow, Capabilities, Integration, Automation,
 * Readiness, Diagnostics and Advanced. Staffing starts with Provider and
 * Agent-orchestration mode, followed by presets and the roster's per-subagent
 * model and effort. Workflow covers the research loop and the Digester.
 * Automation covers the curation threshold and the autonomy settings.
 * Integration covers provider-integration consent. Capabilities shows host
 * availability and toolchain settings. Readiness lists host checks and their
 * setup actions. Proposed changes appear beside the rows they would change
 * or at the top of the section when no row is drawn.
 */

interface GroupSpec {
  id: string;
  label: string;
  help?: string;
  fields: FieldSpec[];
}

const GROUPS: GroupSpec[] = [
  {
    id: "staffing",
    label: "Staffing",
    help: "Your provider and your agent team. Tune each subagent's model and effort; the main Assistant/Orchestrator follow your provider's settings. The team composition itself is set at onboarding.",
    fields: [
      { path: "provider", label: "Provider", type: "enum", options: PROVIDER_MEMBERS },
      {
        path: "assistant_orchestrator",
        label: "Agent-orchestration mode",
        type: "assistant_orchestrator",
        help: "Run the Assistant and Orchestrator as two parallel main threads (split) or one merged thread (joint).",
      },
    ],
  },
  {
    id: "workflow",
    label: "Workflow",
    help: "How the research loop runs.",
    fields: [
      {
        path: "workflow.max_rounds",
        label: "Max critic rounds",
        type: "number",
        // The help of the round budget, and what 0 does
        help: "The most Author–Critic rounds a loop can run. At 0, the loop skips Critic rounds and the target completes when marked completed. Unjudged results can then be curated. A standing failing verdict still blocks curation.",
      },
      {
        path: "workflow.verdict_threshold",
        label: "Verdict threshold",
        type: "enum",
        options: VERDICT_MEMBERS,
        help: "NOISSUE always passes the severity check. Other Critic verdicts at least this severe block review approval.",
      },
      {
        path: "workflow.review_threshold",
        label: "Review threshold",
        type: "enum",
        options: VERDICT_MEMBERS,
        help: "Reviewer verdicts at least this severe flag the node; milder verdicts record the local review pass.",
      },
      {
        path: "workflow.knowledge_source_strictness",
        label: "Knowledge-source strictness",
        type: "enum",
        options: KNOWLEDGE_SOURCE_STRICTNESS_MEMBERS,
      },
      {
        path: "workflow.make_plan_if_none_present",
        label: "Make a plan if none present",
        type: "bool",
        help: "Whether a new target starts with the make-a-plan step; each target can override it.",
      },
      { path: "workflow.labels_locked", label: "Lock stable-label renames", type: "bool" },
      {
        path: "workflow.flag_repair_mode",
        label: "Flag repair mode",
        type: "bool",
        help: FLAG_REPAIR_HELP,
      },
      { path: "digester.notes_enabled", label: "Digester notes", type: "bool" },
      { path: "digester.emit_prenodes", label: "Digester emits prenodes", type: "bool" },
    ],
  },
  {
    id: "capabilities",
    label: "Capabilities",
    help: "Toolchains agents may use. Pick a capability to enable it and set how it runs. An undetected toolchain is recoverable — point it at a binary or a routing command.",
    // Rendered as a master–detail view driven by CAPABILITIES, not flat rows.
    fields: [],
  },
  {
    id: "integration",
    label: "Integration",
    help: "How OpenPhysics integrates with your provider — invasive actions it takes outside its own files. The first-run wizard asks for these as consent; they are user-global by default, so set them on the user layer to apply across projects.",
    fields: [
      {
        path: "integration.transcript_reading",
        label: "Read provider transcripts",
        type: "bool",
        help: "Let OpenPhysics read your provider's session transcripts to attribute graph changes to the agent turns that made them.",
      },
      {
        path: "integration.auto_whitelist_tools",
        label: "Auto-approve OpenPhysics tools",
        type: "bool",
        help: "On project setup, pre-approve OpenPhysics' MCP tools with your provider so the agent is not prompted for permission on every graph interaction.",
      },
      {
        path: "integration.suppress_consent_prompt",
        label: "Don't ask again for new projects",
        type: "bool",
        help: "Skip the setup wizard's Integration consent questions on new projects; the two switches above then apply as set here.",
      },
      {
        path: "integration.allow_adhoc_dependencies",
        label: "Allow ad-hoc dependencies",
        type: "bool",
        help: "Let subagents install packages beyond the listed capabilities into the project venv (uv pip install / uv run --with). When off, the skill body tells the agent to use only the provided packages and escalate if it needs more.",
      },
    ],
  },
  {
    id: "automation",
    label: "Automation",
    help: "What the agents do on their own initiative.",
    fields: [
      {
        path: "curator.poke_when_approved_prenodes_exceeds",
        // The label of the Curator's poke threshold
        label: "Curation: suggest when prenodes awaiting curation exceed",
        type: "number",
      },
      // The autonomy family: each leaf delegates one decision that is otherwise
      // the user's, and the umbrella delegates all of them at once. Grouped
      // under one heading so the set reads as a set; the config stays flat.
      {
        path: "workflow.auto_target",
        label: "Auto-target",
        type: "bool",
        section: "Autonomy",
        // The help of the auto-target setting
        help: "Agents may ready and activate draft targets themselves, resume a blocked or completed target, accept a blocked result or an incomplete report's remainder, mark any target completed (leaving its confirmation to you), and edit a target without your accept; these decisions are otherwise yours.",
      },
      {
        path: "workflow.auto_guidance",
        label: "Auto-enable project guidance",
        type: "bool",
        section: "Autonomy",
        help: "Lessons the agents record take effect at once instead of waiting for your approval.",
      },
      {
        path: "workflow.auto_node_edits",
        label: "Allow agent node edits",
        type: "bool",
        section: "Autonomy",
        // The sentence on what agent node edits let an agent delete
        help: AGENT_NODE_EDITS_HELP,
      },
      {
        path: "workflow.auto_flag_clearing",
        label: "Allow agent flag-clearing",
        type: "bool",
        section: "Autonomy",
        help: AGENT_FLAG_CLEARING_HELP,
      },
      {
        path: "workflow.full_auto",
        label: "Full auto",
        type: "bool",
        section: "Autonomy",
        help: "Turns on every setting above for as long as it is on; each keeps its own value underneath, so switching this off restores them.",
      },
    ],
  },
  {
    id: "readiness",
    // The Readiness group's name and its help line
    label: "Readiness",
    help: "Every check on this project's setup, its provider and its capabilities, the most severe first.",
    // Drawn from the host state's readiness envelope, not from config rows.
    fields: [],
  },
  {
    id: "diagnostics",
    label: "Diagnostics",
    help: "Operational logging.",
    fields: [
      { path: "logging.profile", label: "Log profile", type: "text" },
      { path: "logging.max_file_mb", label: "Max log file (MB)", type: "number" },
      { path: "logging.keep_archives", label: "Archives kept", type: "number" },
      { path: "logging.lock_timeout_ms", label: "Lock timeout (ms)", type: "number" },
      { path: "logging.stderr_cooldown_seconds", label: "stderr cooldown (s)", type: "number" },
    ],
  },
  {
    id: "advanced",
    label: "Advanced",
    help: "Agent-context tuning: caps on the lists agents see in tool responses (not your display).",
    fields: [
      { path: "summaries.prenode_queue_display_cap", label: "Prenode-queue cap", type: "number" },
      { path: "summaries.verification_frontier_display_cap", label: "Verification-frontier cap", type: "number" },
      { path: "summaries.review_blockers_display_cap", label: "Review-blockers cap", type: "number" },
      { path: "summaries.pending_closure_display_cap", label: "Pending-closure cap", type: "number" },
      { path: "summaries.flagged_display_cap", label: "Flagged cap", type: "number" },
      { path: "summaries.recent_delegation_events_display_cap", label: "Recent-delegation-events cap", type: "number" },
      { path: "summaries.unclustered_display_cap", label: "Unclustered cap", type: "number" },
      { path: "summaries.nodes_by_status_page_size", label: "Nodes-by-status page size", type: "number" },
    ],
  },
];

function sectionOfField(path: string): string | undefined {
  return GROUPS.find(group => group.fields.some(field => field.path === path))?.id;
}

/** The Readiness group's headings, one per status. */
const READINESS_HEADINGS: Record<ReadinessStatus, string> = {
  // The Readiness group's four headings
  blocking: "Blocking",
  unknown: "Unknown",
  warning: "Warning",
  ready: "Ready",
};

/** The statuses in the order the Readiness group lists them: the
 *  vocabulary ranks them least to most severe, and the list puts the most
 *  severe first. */
const READINESS_ORDER: readonly ReadinessStatus[] = [...READINESS_STATUS_MEMBERS].reverse();

/** Open the Readiness group, with an optional check to scroll to and focus. */
export interface SettingsFocus {
  group: "readiness";
  checkId?: string;
}

/** The focus on the Readiness group, on `checkId` where one is given. */
export function readinessFocus(checkId?: string): SettingsFocus {
  return checkId === undefined ? { group: "readiness" } : { group: "readiness", checkId };
}

export class SettingsPanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsSettings";

  protected readonly options: WebviewPanelOptions;
  private viewEpoch = 0;
  /**
   * A view can issue several fast refreshes (SSE, a local mutation, and a
   * manual refresh).  The newest request owns publication for this view, so a
   * slower earlier response cannot restore stale resolved settings afterwards.
   */
  private fastRequestEpoch = 0;
  private writeTail = Promise.resolve();

  constructor(
    private readonly context: vscode.ExtensionContext,
    private readonly clientProvider: ClientProvider,
    private readonly appendLine: (line: string) => void,
    private readonly hostDependencies: HostStateMutationDependencies = NO_HOST_DEPENDENCIES,
  ) {
    super();
    this.options = {
      viewType: SettingsPanel.viewType,
      title: "OpenPhysics Settings",
      viewColumn: vscode.ViewColumn.Active,
      localResourceRoots: [webviewVendorRoot(context), webviewDistRoot(context)],
    };
  }

  /** Open on a setting or on Readiness before starting the panel's reads.
   *  A setting scrolls into view. A named readiness check also makes the host
   *  report stale and receives focus when drawn from a current report. */
  async open(target?: string | SettingsFocus | null): Promise<void> {
    if (!this.hasPanel) {
      this.viewEpoch += 1;
    }
    this.ensurePanel();
    if (typeof target === "string") {
      const name = settingNameOf(target);
      const home = stagedSettingHome(name, sectionOfField);
      if (home.panel === "settings") {
        this.postForEpoch("focus-setting", {
          name, group: home.group, capabilityId: home.capabilityId,
        }, this.viewEpoch);
      }
    } else if (target?.group === "readiness") {
      this.postForEpoch(
        "focus-readiness",
        target.checkId === undefined ? {} : { checkId: target.checkId },
        this.viewEpoch,
      );
      if (typeof target.checkId === "string" && target.checkId) {
        this.hostDependencies.invalidateHostState();
      }
    }
    try {
      await this.refresh();
    } finally {
      // Opening a panel may attach to an already-running coordinator flight or
      // reuse its completed cache.  This is intentionally detached: panel open
      // remains a fast settings operation and never waits for host probes. The
      // Readiness group is drawn from the host state alone, so it is published
      // and read whether or not the settings read succeeded.
      const epoch = this.viewEpoch;
      this.publishHostState(this.hostDependencies.hostStateProvider(), epoch);
      void this.ensureHostState(epoch);
    }
  }

  /** A setup action started from the Readiness group is under way, its
   *  confirmation included. One run at a time. */
  private setupActionRunning = false;

  async refresh(): Promise<void> {
    const fastRequestEpoch = ++this.fastRequestEpoch;
    if (!this.hasPanel) {
      return;
    }
    const epoch = this.viewEpoch;
    const client = await this.clientProvider();
    if (!client || !this.canPostFast(epoch, fastRequestEpoch)) {
      return;
    }
    // This is the fast Settings surface.  Host readiness/capabilities are
    // owned by the shell coordinator and arrive through publishHostState().
    const sideRead = <T>(which: string, read: Promise<T>): Promise<T | undefined> =>
      read.catch(error => {
        this.appendLine(`OpenPhysics settings side read failed (${which}): ${formatError(error)}`);
        return undefined;
      });
    const [resolved, roles, provider, pending] = await Promise.all([
      client.getSettingsResolved(),
      sideRead("roles", client.authoringRoles()),
      sideRead("provider lists", client.providerCapabilities()),
      sideRead("pending edit", client.getPendingConfigEdit()),
    ]);
    if (!this.canPostFast(epoch, fastRequestEpoch)) {
      return;
    }
    const frame: Record<string, unknown> = {
      resolved,
      daemonUrl: client.url,
      providerListsFailed: provider === undefined,
    };
    if (roles !== undefined) {
      frame.mustBeMain = Array.isArray(roles)
        ? roles.filter(role => role.must_be_main).map(role => role.role_id)
        : [];
    }
    if (pending !== undefined) {
      const edit = pending?.pending_edit;
      frame.stagedSettings = isRecord(edit?.fields)
        ? stagedSettingEntries(edit.fields, sectionOfField).filter(entry => entry.panel === "settings")
        : [];
      frame.editToken = typeof edit?.edit_token === "string" ? edit.edit_token : null;
    }
    if (provider !== undefined) {
      Object.assign(frame, this.providerLists(provider));
    }
    this.postFastForRequest(frame, epoch, fastRequestEpoch);
  }

  private providerLists(provider: ProviderCapabilitiesResponse): Record<string, unknown> {
    const caps: Record<string, unknown> = provider?.capabilities ?? {};
    const asStrList = (v: unknown): string[] =>
      Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
    const asStrListMap = (v: unknown): Record<string, string[]> => {
      const out: Record<string, string[]> = {};
      if (v && typeof v === "object" && !Array.isArray(v)) {
        for (const [key, value] of Object.entries(v as Record<string, unknown>)) {
          if (Array.isArray(value)) { out[key] = asStrList(value); }
        }
      }
      return out;
    };
    return {
      modelCandidates: asStrList(caps.model_candidates),
      effortCandidates: asStrList(caps.effort_candidates),
      effortCandidatesByModel: asStrListMap(caps.effort_candidates_by_model),
      staffingPresets: Array.isArray(caps.staffing_presets)
        ? (caps.staffing_presets as unknown[]).filter(
            (p): p is Record<string, unknown> => !!p && typeof p === "object" && typeof (p as Record<string, unknown>).id === "string"
          )
        : [],
      staffingPresetCurrent: provider && typeof provider.staffing_preset_current === "string"
        ? provider.staffing_preset_current
        : null,
      // How the active harness treats each staffing row's requested model and
      // effort (`resolve_model_effort`, keyed by member uid). The grid renders
      // one chip per graded dimension; the adapters' own `note` strings are
      // authored for diagnostics and stay in the payload unrendered.
      modelEffortResolution:
        provider
        && provider.model_effort_resolution
        && typeof provider.model_effort_resolution === "object"
          ? (provider.model_effort_resolution as Record<string, unknown>)
          : {},
      activeProvider: provider ? provider.provider : null,
      // The harness's product name, which the chips address the user with.
      providerLabel:
        provider && typeof provider.provider === "string"
          ? (PROVIDER_LABELS[provider.provider as Provider] || provider.provider)
          : null,
    };
  }

  /**
   * Shell-owned host publication boundary.  The shell calls this after its
   * guarded ExtensionHostState update; the panel maps only the slow fields to
   * independent webview messages, retaining stale display data while loading
   * or recovering from a transient error.
   */
  public publishHostState(host: SettingsHostState, epoch = this.viewEpoch): void {
    if (!this.canPost(epoch)) {
      return;
    }
    const payload = this.hostPayload(host);
    if (host.disconnected) {
      this.postForEpoch("host-disconnected", payload, epoch);
    } else if (host.current) {
      this.postForEpoch("host-result", payload, epoch);
    } else if (host.error) {
      this.postForEpoch("host-error", { ...payload, message: host.error }, epoch);
    } else {
      this.postForEpoch("host-loading", payload, epoch);
    }
  }

  protected onPanelDisposed(): void {
    // Any result from a detached fast/host operation must fail the view fence
    // before it reaches postMessage after a close/reopen.
    this.viewEpoch += 1;
  }

  private hostPayload(host: SettingsHostState): Record<string, unknown> {
    const payload: Record<string, unknown> = {
      hostCurrent: host.current,
      hostLoading: host.loading,
      hostStale: host.stale,
      hostDisconnected: host.disconnected,
      hostEpoch: host.epoch,
    };
    // Only same-generation stale data is displayable. A scope/generation
    // transition has no last-good value, so explicitly clear each slow field
    // instead of letting the webview reducer retain a prior connection's
    // availability, children, overrides, or Git identity.
    if (!host.current && !host.stale) {
      payload.availability = {};
      payload.overrides = {};
      payload.children = {};
      payload.identity = {};
      payload.environment = {};
      payload.readinessChecks = [];
      payload.setupActions = [];
    } else if (host.readiness !== undefined) {
      payload.availability = capabilityAvailability(host.readiness);
      // The Readiness group's list: the envelope's checks and the setup
      // actions it offers, each empty where the envelope has no such key.
      payload.readinessChecks = Array.isArray(host.readiness.checks)
        ? host.readiness.checks.slice()
        : [];
      payload.setupActions = Array.isArray(host.readiness.setup_actions)
        ? host.readiness.setup_actions.slice()
        : [];
    }
    if ((host.current || host.stale) && host.capabilities !== undefined) {
      payload.overrides = overridesFromReport(host.capabilities);
      payload.children = childrenFromReport(host.capabilities);
      payload.identity = identityFromReport(host.capabilities);
      payload.environment = environmentFromReport(host.capabilities);
    }
    if (host.completedAt !== undefined) {
      payload.completedAt = host.completedAt;
    }
    return payload;
  }

  private canPost(epoch: number): boolean {
    return this.hasPanel && epoch === this.viewEpoch;
  }

  private canPostFast(viewEpoch: number, fastRequestEpoch: number): boolean {
    return this.canPost(viewEpoch) && fastRequestEpoch === this.fastRequestEpoch;
  }

  private postForEpoch(
    type: string,
    payload: Record<string, unknown>,
    epoch: number,
  ): boolean {
    // Keep this guard immediately adjacent to the actual post: a view can be
    // disposed while any preceding await is settling.
    if (!this.canPost(epoch)) {
      return false;
    }
    this.post(type, payload);
    return true;
  }

  /** Publish a known fast result as the newest fast request for this view. */
  private postFast(payload: Record<string, unknown>, viewEpoch: number): boolean {
    if (!this.canPost(viewEpoch)) {
      return false;
    }
    const fastRequestEpoch = ++this.fastRequestEpoch;
    return this.postFastForRequest(payload, viewEpoch, fastRequestEpoch);
  }

  private postFastForRequest(
    payload: Record<string, unknown>,
    viewEpoch: number,
    fastRequestEpoch: number,
  ): boolean {
    // Keep the latest-request guard immediately next to postMessage for the
    // same reason as the view/disposal guard: promises can settle in reverse.
    if (!this.canPostFast(viewEpoch, fastRequestEpoch)) {
      return false;
    }
    this.post("settings-fast", payload);
    return true;
  }

  private async refreshForEpoch(epoch: number): Promise<void> {
    if (this.canPost(epoch)) {
      await this.refresh();
    }
  }

  private async refreshAndScheduleHostState(epoch = this.viewEpoch): Promise<void> {
    try {
      await this.refreshForEpoch(epoch);
    } finally {
      this.hostDependencies.scheduleHostState();
    }
  }

  private async afterHostMutation(epoch: number): Promise<void> {
    this.hostDependencies.invalidateHostState();
    await this.refreshAndScheduleHostState(epoch);
  }

  private async ensureHostState(epoch: number): Promise<void> {
    try {
      await this.hostDependencies.ensureHostState();
    } catch (error) {
      // The coordinator normally publishes the error itself.  Keep a detached
      // optional adapter from becoming an unhandled rejection, while allowing
      // a shell publication (if any) to carry the displayable stale value.
      this.appendLine(`OpenPhysics settings host-state ensure failed: ${error instanceof Error ? error.message : String(error)}`);
      return;
    }
    if (this.canPost(epoch)) {
      this.publishHostState(this.hostDependencies.hostStateProvider(), epoch);
    }
  }

  protected handleError(error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    this.appendLine(`OpenPhysics settings action failed: ${message}`);
    vscode.window.showErrorMessage(`OpenPhysics settings action failed: ${message}`);
  }

  protected async handleMessage(message: any): Promise<void> {
    if (message?.type === "refresh-all") {
      // Manual re-sync surfaced in Diagnostics: re-polls the daemon and refreshes
      // every open panel. State is push-driven in normal operation, so this is the
      // escape hatch if a view looks stale. Handled before the client guard so it
      // works mid-outage.
      await vscode.commands.executeCommand("openphysics.refresh");
      return;
    }
    if (message?.type === "client-defect") {
      // A rendering defect can be reported even without an engine connection.
      this.appendLine(`OpenPhysics settings client defect: ${String(message.detail)}`);
      return;
    }
    if (message?.type === "restart-daemon") {
      // Debug control surfaced in Diagnostics; routes to the daemon-lifecycle
      // command so the extension owns the respawn. Works even mid-outage (no
      // client needed), so handle it before the client guard below.
      await vscode.commands.executeCommand("openphysics.restartDaemon");
      return;
    }
    if (message?.type === "stop-daemon") {
      // Same routing as restart: the extension host owns engine lifecycle, and
      // the command works with no client installed.
      await vscode.commands.executeCommand("openphysics.stopDaemon");
      return;
    }
    const actionEpoch = this.viewEpoch;
    if (message?.type === "rescan") {
      // Explicit re-scan is the coordinator's one forced slow operation. It
      // must not be replaced with a fast refresh or a panel-owned GET, and it
      // remains callable while the fast client is temporarily absent.
      await this.hostDependencies.rescanHostState();
      if (this.canPost(actionEpoch)) {
        this.publishHostState(this.hostDependencies.hostStateProvider(), actionEpoch);
      }
      return;
    }
    if (message?.type === "readiness-run-action") {
      // The Readiness group's action button. The command owns the run and
      // needs no client from this panel, so the message is taken here.
      await this.runReadinessAction(message.actionId);
      return;
    }
    if (message?.type === "resolve-pending-edit") {
      await this.resolve(message, actionEpoch);
      return;
    }
    if (message?.type === "patch" && message.path === "provider") {
      await this.switchProvider(message, actionEpoch);
      return;
    }
    if (["patch", "reset", "staff-patch", "staff-preset", "assistant-orchestrator", "pick_file"].includes(message?.type)) {
      const followUp = await this.enqueueWrite(async () => {
        const client = await this.clientProvider();
        return client && this.writeSetting(client, message, actionEpoch);
      });
      await followUp?.();
      return;
    }
    await this.handleClientMessage(message, actionEpoch);
  }

  private enqueueWrite<T>(write: () => Promise<T>): Promise<T> {
    const result = this.writeTail.then(write);
    this.writeTail = result.then(() => undefined, () => undefined);
    return result;
  }

  private async resolve(message: Record<string, unknown>, actionEpoch: number): Promise<void> {
    const { accept, editToken, paths, requestId } = message;
    try {
      if (typeof accept !== "boolean") {
        return;
      }
      const outcome = await this.enqueueWrite(() =>
        resolveStagedSettings(this.clientProvider, accept, editToken, paths, { showSweep: false }),
      );
      if (outcome.kind === "refused") {
        const errors = outcome.errors.join("; ");
        void vscode.window.showWarningMessage(accept
          ? `Could not apply the proposed change: ${errors}`
          : `Could not reject the proposed change: ${errors}`);
      } else if (outcome.kind === "failed") {
        this.appendLine(`OpenPhysics pending-edit resolve failed: ${formatError(outcome.error)}`);
      }
      if (outcome.kind === "settled" && accept) {
        showFlagClearingSweepNotice(outcome.answer);
        // An accepted setting can change the host report's inputs.
        await this.afterHostMutation(actionEpoch);
      } else {
        await this.refreshForEpoch(actionEpoch);
      }
    } finally {
      this.postForEpoch("resolve-ended", typeof requestId === "string" ? { requestId } : {}, actionEpoch);
    }
  }

  private async switchProvider(message: Record<string, unknown>, actionEpoch: number): Promise<void> {
    let attempted = false;
    let switched = false;
    try {
      const answer = await this.enqueueWrite(async () => {
        const client = await this.clientProvider();
        if (!client) {
          return;
        }
        // The switch prepares the new provider and restores its staffing.
        attempted = true;
        return client.updateProvider(String(message.value));
      });
      if (attempted) {
        switched = true;
        showProviderSwitchSetup(answer, this.appendLine);
      }
    } catch (error) {
      if (!attempted || switched) {
        throw error;
      }
      void vscode.window.showErrorMessage(`Failed to set the OpenPhysics provider: ${formatError(error)}`);
    } finally {
      const { requestId } = message;
      if (typeof requestId === "string") {
        this.postForEpoch("provider-switch-ended", { requestId, skipped: !attempted }, actionEpoch);
      }
      if (switched) {
        await this.afterHostMutation(actionEpoch);
      } else if (attempted) {
        await this.refreshForEpoch(actionEpoch);
      }
    }
  }

  private async finishScopedWrite(resolved: Record<string, unknown>, path: string, actionEpoch: number): Promise<void> {
    showFlagClearingSweepNotice(resolved);
    if (hostMutationScope(path)) {
      await this.afterHostMutation(actionEpoch);
    } else {
      this.postFast({ resolved }, actionEpoch);
    }
  }

  private async restoreSetting(client: BackendClient, actionEpoch: number): Promise<void> {
    if (this.canPost(actionEpoch)) {
      const request = ++this.fastRequestEpoch;
      const resolved = await client.getSettingsResolved();
      this.postFastForRequest({ resolved }, actionEpoch, request);
    }
  }

  private async writeSetting(
    client: BackendClient,
    message: any,
    actionEpoch: number,
  ): Promise<(() => Promise<void>) | undefined> {
    if (message.type === "patch") {
      const scope = message.scope === "user" ? "user" : "project";
      const path = String(message.path);
      // Global identity is a host-derived action.  Retained stale identity is
      // display-only until the coordinator reports a current host snapshot.
      if (path === "capabilities.git.use_global_identity"
        && !this.hostDependencies.hostStateProvider().current) {
        return;
      }
      if (path === "workflow.auto_flag_clearing" && message.value === true
        && !await confirmFlagClearingRise(await readFlagClearingWorkflow(client), true)) {
        return () => this.restoreSetting(client, actionEpoch);
      }
      // Auto-enabling guidance hands the approval step to the agents: a lesson
      // they propose composes into bundles before the user has seen it.
      if (path === "workflow.auto_guidance" && message.value === true) {
        let detail =
          "New lessons agents propose will take effect immediately, without your approval. Lessons already pending are not activated by this switch — enable them in the guidance panel.";
        const pending = await pendingLessonCount(client);
        if (pending > 0) {
          detail += pending === 1
            ? " 1 proposed lesson is currently pending."
            : ` ${pending} proposed lessons are currently pending.`;
        }
        const choice = await vscode.window.showWarningMessage(
          "Auto-enable agent guidance?",
          { modal: true, detail },
          "Enable",
        );
        if (choice !== "Enable") {
          return () => this.restoreSetting(client, actionEpoch);
        }
      }
      // The umbrella raises every leaf it covers, flag-clearing included — so
      // when clearing is not already effective, this write sweeps the graph
      // exactly as the leaf's own does, and carries the same warning.
      if (path === "workflow.full_auto" && message.value === true) {
        const confirmed = await confirmFlagClearingRise(await readFlagClearingWorkflow(client), true, FULL_AUTO_CONFIRMATION);
        if (!confirmed) {
          return () => this.restoreSetting(client, actionEpoch);
        }
      }
      const resolved = await client.patchSetting(path, message.value, scope);
      return () => this.finishScopedWrite(resolved, path, actionEpoch);
    } else if (message.type === "reset") {
      const scope = message.scope === "user" ? "user" : "project";
      const path = String(message.path);
      if (isFlagClearingPath(path)) {
        const snapshot = await client.getSettingsResolved().catch(() => undefined);
        const effect = snapshot ? flagClearingResetEffect(snapshot, path, scope) : { before: false, after: true };
        const dialog = path === "workflow.full_auto" ? FULL_AUTO_CONFIRMATION : undefined;
        if (!effect.before && effect.after && !await confirmFlagClearingRise({}, true, dialog)) {
          return () => this.refreshForEpoch(actionEpoch);
        }
      }
      const resolved = await client.resetSetting(path, scope);
      return () => this.finishScopedWrite(resolved, path, actionEpoch);
    } else if (message.type === "staff-patch") {
      // The member patch applies onto the roster the daemon holds, so a commit
      // never carries a copy of the fields it did not edit. The webview has
      // already moved its cached roster; a failed write leaves that cache ahead
      // of the daemon, so refresh to bring it back.
      try {
        await client.patchSetting("staff", message.patch, "project");
      } catch (error) {
        return async () => {
          this.appendLine(`OpenPhysics staffing write failed: ${formatError(error)}`);
          await this.refreshForEpoch(actionEpoch);
        };
      }
      // The backend invalidates readiness (not the capability probe) for a
      // staffing write; schedule the shared composite after fast preparation.
      return () => this.afterHostMutation(actionEpoch);
    } else if (message.type === "staff-preset") {
      // One member patch over the roster as it stands, built by the daemon
      // from the preset's per-role assignments; the refresh brings the rows.
      try {
        await client.applyStaffPreset(String(message.preset));
      } catch (error) {
        return async () => {
          this.appendLine(`OpenPhysics staffing preset failed: ${formatError(error)}`);
          await this.refreshForEpoch(actionEpoch);
        };
      }
      return () => this.afterHostMutation(actionEpoch);
    } else if (message.type === "assistant-orchestrator") {
      const value = message.value === "joint" ? "joint" : "split";
      // Flipping a custom main to a canonical shape strips its non-AO roles off
      // the main slot (the daemon demotes each to its own subagent). Name them and
      // require confirmation so the move is never silent; on cancel, re-post the
      // unchanged settings so the control snaps back to the current shape.
      const demote = Array.isArray(message.confirmDemote)
        ? message.confirmDemote.map((r: unknown) => String(r))
        : [];
      if (demote.length) {
        const choice = await vscode.window.showWarningMessage(
          `Switch to ${value} staffing?`,
          {
            modal: true,
            detail: `These roles currently share the main agent; after the switch each runs as its own subagent: ${demote.join(", ")}.`,
          },
          "Switch",
        );
        if (choice !== "Switch") {
          return () => this.restoreSetting(client, actionEpoch);
        }
      }
      await client.setAssistantOrchestrator(value);
      // This is a validated staffing rewrite and therefore shares the backend's
      // readiness-only invalidation policy.
      return () => this.afterHostMutation(actionEpoch);
    } else if (message.type === "pick_file") {
      // Native picker → OS-aware executability gate → patch. A command override is
      // an argv vector, so the picked file lands as a single-token command list;
      // multi-token commands are edited in the config file (until the list editor).
      const isCommand = message.kind === "command";
      const picked = await vscode.window.showOpenDialog({
        canSelectMany: false,
        canSelectFiles: true,
        canSelectFolders: false,
        openLabel: "Select",
        title: isCommand ? "Select routing command" : "Select binary",
      });
      if (!picked || !picked.length) {
        return;
      }
      const verdict = await client.validateExecutable(picked[0].fsPath);
      if (!verdict.ok) {
        return async () => {
          void vscode.window.showErrorMessage(`Not usable as an executable: ${verdict.reason || picked[0].fsPath}`);
        };
      }
      const value = isCommand ? [verdict.path] : verdict.path;
      await client.patchSetting(String(message.path), value, "project");
      // Setting an override can make the capability available. Invalidate
      // synchronously before the targeted fast refresh.
      return () => this.afterHostMutation(actionEpoch);
    }
  }

  private async handleClientMessage(message: any, actionEpoch: number): Promise<void> {
    const client = await this.clientProvider();
    if (!client || !this.canPost(actionEpoch)) {
      return;
    }
    if (message.type === "open_readme") {
      const uri = vscode.Uri.joinPath(this.context.extensionUri, "media", "script-substitution.md");
      await vscode.commands.executeCommand("markdown.showPreview", uri);
    } else if (message.type === "install_capability") {
      await this.installCapability(String(message.capabilityId || ""));
    } else if (message.type === "rebuild_environment") {
      await this.rebuildEnvironment();
    }
  }

  /**
   * Run one setup action the Readiness group's button names, and answer the
   * page with the run's end in every case, so its buttons come back live: at
   * once for a message dropped (the host state not current, the action not
   * offered by its envelope, a run under way), when the command has settled
   * for one run. The end goes to the page open when it is sent.
   */
  private async runReadinessAction(actionId: unknown): Promise<void> {
    try {
      if (this.setupActionRunning) {
        return;
      }
      const host = this.hostDependencies.hostStateProvider();
      if (!host.current || typeof actionId !== "string") {
        return;
      }
      const action = (host.readiness?.setup_actions ?? []).find(
        offered => !!offered && typeof offered === "object" && offered.id === actionId,
      );
      if (!action) {
        return;
      }
      this.setupActionRunning = true;
      try {
        if (!(await confirmSetupAction(action))) {
          return;
        }
        // The command runs the action, refreshes the host state and shows the
        // result, its own checks standing.
        await vscode.commands.executeCommand("openphysics.runProviderSetupAction", action.id);
      } finally {
        this.setupActionRunning = false;
      }
    } finally {
      this.postForEpoch("readiness-action-ended", {}, this.viewEpoch);
    }
  }

  private async rebuildEnvironment(): Promise<void> {
    const actionEpoch = this.viewEpoch;
    const client = await this.clientProvider();
    if (!client || !this.canPost(actionEpoch)) {
      return;
    }
    let started = false;
    try {
      // Fire-and-notify, exactly as Install: the daemon validates pre-flight
      // synchronously and starts a worker, so ok means "started", not "rebuilt".
      // Completion arrives over settings_changed and renders the environment
      // block's rebuild_state / rebuild_message.
      const result = await client.rebuildProjectEnvironment();
      if (result && result.ok) {
        this.hostDependencies.invalidateHostState();
        started = true;
        vscode.window.showInformationMessage(
          String(result.message || "Rebuilding the project's Python environment…")
        );
      } else {
        vscode.window.showErrorMessage(
          String(
            (result && result.message)
              || "Could not rebuild the project's Python environment."
          )
        );
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      vscode.window.showErrorMessage(`Environment rebuild failed: ${message}`);
    }
    if (started) {
      await this.refreshAndScheduleHostState();
    } else if (this.canPost(actionEpoch)) {
      await this.refresh();
    }
  }

  private async installCapability(capabilityId: string): Promise<void> {
    const actionEpoch = this.viewEpoch;
    if (!capabilityId || !this.hostDependencies.hostStateProvider().current) {
      return;
    }
    const client = await this.clientProvider();
    if (!client || !this.canPost(actionEpoch)) {
      return;
    }
    let installStarted = false;
    try {
      // Fire-and-notify: the daemon validates pre-flight synchronously and
      // starts a worker; ok means "started", not "installed". Completion arrives
      // via settings_changed SSE (the host refreshes this panel), rendering the
      // row's install_state (running → available / failed note).
      const result = await client.installCapability(capabilityId);
      if (result && result.ok) {
        // Install start is a host mutation boundary. Invalidate before any
        // settings refresh so stale availability cannot become authoritative;
        // the local scheduler makes this converge without awaiting SSE.
        this.hostDependencies.invalidateHostState();
        installStarted = true;
        vscode.window.showInformationMessage(
          String(result.message || `Installing ${capabilityId}…`)
        );
      } else {
        vscode.window.showErrorMessage(
          String((result && result.message) || `Could not install ${capabilityId}.`)
        );
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      vscode.window.showErrorMessage(`Install failed: ${message}`);
    }
    // A started job renders "Installing…" locally even if its SSE frame is
    // delayed or lost. A pre-flight error gets only the ordinary fast refresh:
    // it was not a host mutation and must not create unrelated host work.
    if (installStarted) {
      await this.refreshAndScheduleHostState();
    } else if (this.canPost(actionEpoch)) {
      await this.refresh();
    }
  }

  protected renderHtml(webview: vscode.Webview): string {
    return settingsHtml(
      GROUPS,
      smartFieldKatexAssets(this.context, webview),
      smartFieldScriptUri(this.context, webview).toString(),
      webview
    );
  }
}

export function settingsHtml(
  groups: GroupSpec[],
  assets: SmartFieldKatexAssets,
  smartFieldSrc: string,
  webview: vscode.Webview
): string {
  const token = nonce();
  const groupsJson = JSON.stringify(groups);
  const capabilitiesJson = JSON.stringify(CAPABILITIES);
  const operatingModesJson = JSON.stringify([...OPERATING_MODES]);
  const aoMembersJson = JSON.stringify([...ASSISTANT_ORCHESTRATOR_MEMBERS]);
  const identityScopesJson = JSON.stringify([...IDENTITY_WRITE_SCOPES]);
  const readinessOrderJson = JSON.stringify(READINESS_ORDER);
  const readinessHeadingsJson = JSON.stringify(READINESS_HEADINGS);
  return `<!doctype html>
<html>
<head>
  <meta charset="UTF-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${token}'; style-src 'unsafe-inline' ${webview.cspSource}; font-src ${webview.cspSource} data:;">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="stylesheet" href="${assets.cssHref}">
  <style>
    ${baseStyles()}
    ${INLINE_MARKDOWN_STYLE}
    .layout { display: grid; grid-template-columns: minmax(150px, 200px) 1fr; min-height: 100vh; }
    .rail { border-right: 1px solid var(--vscode-panel-border); padding: 8px; box-sizing: border-box; }
    .rail button { display: block; width: 100%; text-align: left; margin: 2px 0; background: transparent; color: var(--vscode-foreground); border-color: transparent; }
    .rail button.active { background: var(--vscode-list-activeSelectionBackground); color: var(--vscode-list-activeSelectionForeground); }
    .content { padding: 12px 16px; box-sizing: border-box; }
    h2 { margin: 0; }
    .header { display: flex; gap: 12px; align-items: center; }
    #group-actions { display: inline-flex; gap: 6px; }
    .search { width: 100%; box-sizing: border-box; margin-bottom: 8px; }
    .gtag { font-size: 11px; }
    .row.unavailable .label, .row.unavailable .control input, .row.unavailable .control select { opacity: 0.55; }
    .warn { color: var(--vscode-editorWarning-foreground, var(--vscode-descriptionForeground)); cursor: help; }
    .row { display: grid; grid-template-columns: 1fr auto; gap: 8px; align-items: center; padding: 8px 0; border-top: 1px solid var(--vscode-panel-border); }
    /* Subsection heading inside a group's row list: a labelled break, so a
       related family of knobs reads as one block. Presentation only. */
    .subsection { margin: 16px 0 0; padding: 6px 0 2px; border-top: 1px solid var(--vscode-panel-border); font-size: 11px; letter-spacing: 0.08em; text-transform: uppercase; color: var(--vscode-descriptionForeground); }
    .subsection + .row { border-top: none; }
    .row .label { font-weight: 600; }
    .row .help { font-weight: 400; }
    .row.overridden .label { border-left: 2px solid var(--vscode-charts-blue, var(--vscode-focusBorder)); padding-left: 6px; margin-left: -8px; }
    .control { display: flex; gap: 6px; align-items: center; justify-content: flex-end; }
    .control input[type=number], .control input[type=text] { width: 120px; }
    /* Fixed badge box + reserved reset slot keep the right-aligned control
       cluster from ragged-shifting row to row (·default/·user/·project differ in
       width; ⟲ is only live on project-overridden rows). */
    .badge { font-size: 11px; color: var(--vscode-descriptionForeground); white-space: nowrap; display: inline-block; min-width: 4em; text-align: left; }
    .iconbtn { background: transparent; color: var(--vscode-textLink-foreground); border-color: transparent; padding: 0 4px; }
    /* Reserve the slot (override the UA hidden-attribute display:none) so a row
       with no live reset does not let its cluster slide right. */
    .iconbtn[hidden] { display: inline-block; visibility: hidden; }
    .expand { background: transparent; color: var(--vscode-foreground); border-color: transparent; padding: 0 4px; }
    .stack { grid-column: 1 / -1; margin: 6px 0 2px; padding: 6px 8px; background: var(--vscode-textCodeBlock-background); border-radius: 4px; }
    .stack-caption { font-size: 11px; color: var(--vscode-descriptionForeground); margin-bottom: 4px; }
    .layer { display: grid; grid-template-columns: 64px 1fr 64px auto; gap: 8px; align-items: center; padding: 4px 6px; border-radius: 4px; }
    .layer.applied { background: var(--vscode-list-activeSelectionBackground); color: var(--vscode-list-activeSelectionForeground); }
    .layer.inherits .layer-value { opacity: 0.55; }
    .layer-name { font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; color: var(--vscode-descriptionForeground); }
    .layer.applied .layer-name { color: inherit; }
    .layer input[type=number], .layer input[type=text] { width: 110px; }
    .applied-mark { font-size: 11px; font-weight: 600; text-align: right; }
    .layer-readonly { opacity: 0.85; }
    .pending-edit { margin: 8px 0; padding: 8px; border: 1px solid var(--vscode-editorWarning-foreground, var(--vscode-panel-border)); border-radius: 4px; background: var(--vscode-inputValidation-warningBackground, transparent); }
    .pending-edit-head { margin-bottom: 6px; }
    .row > .pending-edit { grid-column: 1 / -1; }
    .pending-edit-row { margin: 2px 0; overflow-wrap: anywhere; }
    .pending-edit-value { white-space: pre-wrap; overflow-wrap: anywhere; }
    .pending-edit .actions { display: flex; gap: 6px; margin-top: 6px; }
    /* Capabilities master–detail */
    .breadcrumb { font-size: 12px; color: var(--vscode-descriptionForeground); margin: 0 0 10px; }
    .breadcrumb a { color: var(--vscode-textLink-foreground); cursor: pointer; text-decoration: none; }
    .breadcrumb a:hover { text-decoration: underline; }
    .cap-list { display: flex; flex-direction: column; gap: 8px; }
    .cap-card { display: grid; grid-template-columns: 4px 1fr auto; gap: 10px; align-items: center;
      border: 1px solid var(--vscode-panel-border); border-radius: 6px; padding: 0; overflow: hidden; cursor: pointer; background: transparent; text-align: left; }
    .cap-card:hover { background: var(--vscode-list-hoverBackground); }
    /* Child combinator is load-bearing: KaTeX (loaded in this webview) marks
       accented glyphs with class "accent"; a descendant selector would restyle
       any such math rendered inside a card. */
    .cap-card > .accent { align-self: stretch; background: var(--vscode-charts-blue, var(--vscode-focusBorder)); }
    .cap-card.unavail > .accent { background: var(--vscode-descriptionForeground); }
    .cap-card.off > .accent { background: var(--vscode-input-border, var(--vscode-panel-border)); }
    .cap-card .cap-main { padding: 10px 0; }
    .cap-card.dim .cap-name, .cap-card.dim .cap-blurb { opacity: 0.6; }
    .cap-name { font-weight: 600; }
    .cap-blurb { font-size: 12px; color: var(--vscode-descriptionForeground); margin-top: 2px; }
    .cap-right { display: flex; gap: 8px; align-items: center; padding-right: 12px; }
    .pill { font-size: 11px; padding: 1px 8px; border-radius: 10px; white-space: nowrap;
      background: var(--vscode-badge-background); color: var(--vscode-badge-foreground); }
    .pill.state-ok { background: var(--vscode-charts-green, var(--vscode-testing-iconPassed)); color: var(--vscode-editor-background); }
    .pill.state-warn { background: var(--vscode-charts-yellow, var(--vscode-editorWarning-foreground)); color: var(--vscode-editor-background); }
    .pill.state-off { background: var(--vscode-input-border, var(--vscode-panel-border)); color: var(--vscode-foreground); }
    .subsection { margin-top: 14px; border-top: 1px solid var(--vscode-panel-border); padding-top: 8px; }
    .subsection-title { font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em;
      color: var(--vscode-descriptionForeground); margin-bottom: 4px; }
    .row.dim .label { opacity: 0.6; }
    .badge.state-ok { color: var(--vscode-charts-green, var(--vscode-testing-iconPassed)); }
    .subsection .note.warn { color: var(--vscode-editorWarning-foreground); font-size: 12px; margin: 2px 0 6px; }
    .subsection .note.warn code { font-family: var(--vscode-editor-font-family); }
    .chevron { color: var(--vscode-descriptionForeground); }
    .infobox { border: 1px solid var(--vscode-panel-border); border-left: 3px solid var(--vscode-charts-blue, var(--vscode-focusBorder));
      border-radius: 4px; padding: 8px 10px; margin: 0 0 12px; font-size: 13px; }
    .infobox.warn { border-left-color: var(--vscode-editorWarning-foreground, var(--vscode-charts-yellow)); }
    .infobox .note { color: var(--vscode-editorWarning-foreground, var(--vscode-descriptionForeground)); margin-top: 4px; font-size: 12px; }
    /* A missing or stale host report is neither success nor failure for the
       Settings model. Keep it visually neutral and expose changes politely to
       assistive technology while retained probe details stay display-only. */
    .host-state { border: 1px solid var(--vscode-panel-border); border-left: 3px solid var(--vscode-descriptionForeground);
      border-radius: 4px; padding: 8px 10px; margin: 0 0 12px; color: var(--vscode-descriptionForeground); font-size: 12px; }
    .pill.state-unknown { background: var(--vscode-input-border, var(--vscode-panel-border)); color: var(--vscode-foreground); }
    /* The Readiness group: a heading per status, then its checks. A served
       message or remedy keeps its line breaks and wraps anywhere, so a long
       path or command never widens the panel. */
    .readiness-heading { margin: 16px 0 0; padding: 6px 0 2px; font-size: 11px; letter-spacing: 0.08em; text-transform: uppercase; color: var(--vscode-descriptionForeground); }
    .readiness-row { padding: 8px 0; border-top: 1px solid var(--vscode-panel-border); }
    .readiness-label { font-weight: 600; }
    .readiness-text { margin: 4px 0 0; white-space: pre-wrap; overflow-wrap: anywhere; }
    .readiness-remedy { color: var(--vscode-descriptionForeground); }
    .readiness-actions { margin-top: 6px; }
    .fileselect { display: flex; gap: 6px; align-items: center; justify-content: flex-end; }
    .fileselect .pathval { font-family: var(--vscode-editor-font-family, monospace); font-size: 12px;
      color: var(--vscode-descriptionForeground); max-width: 280px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .fileselect .pathval.unset { font-style: italic; }
    .readmore { font-size: 12px; }
    .readmore a { color: var(--vscode-textLink-foreground); cursor: pointer; }
    .mode-note { font-size: 12px; color: var(--vscode-descriptionForeground); padding: 6px 0; }
    .row.string-list { align-items: start; }
    .sl-control { flex-direction: column; align-items: stretch; gap: 6px; min-width: 60%; }
    .sl-items { display: flex; flex-direction: column; gap: 4px; }
    .sl-item { display: flex; gap: 6px; align-items: center; }
    .sl-item .sl-input { flex: 1; min-width: 200px; font-family: var(--vscode-editor-font-family, monospace); font-size: 12px; }
    .sl-actions { display: flex; gap: 6px; align-items: center; justify-content: flex-end; }
  </style>
</head>
<body>
  <div class="layout">
    <div class="rail" id="rail"></div>
    <div class="content">
      <input id="search" type="text" class="search" placeholder="Search all settings…" />
      <div class="header"><h2 id="group-title"></h2><span id="group-actions"></span></div>
      <p class="muted" id="group-help"></p>
      <div id="rows"></div>
    </div>
  </div>
  <script nonce="${token}" src="${assets.scriptSrc}"></script>
  <script nonce="${token}" src="${smartFieldSrc}"></script>
  <script nonce="${token}">
    const vscode = acquireVsCodeApi();
    OPSmartField.init(vscode);
    const GROUPS = ${groupsJson};
    const CAPABILITIES = ${capabilitiesJson};
    const OPERATING_MODES = ${operatingModesJson};
    const AO_MEMBERS = ${aoMembersJson};
    const IDENTITY_WRITE_SCOPES = ${identityScopesJson};
    const READINESS_ORDER = ${readinessOrderJson};
    const READINESS_HEADINGS = ${readinessHeadingsJson};
    let resolved = null;
    const pageId = crypto.getRandomValues(new Uint32Array(4)).join('-');
    let requestSequence = 0;
    let resolveRequest;
    let providerSwitch;
    let stagedSettings = [];
    let editToken = null;
    let activeGroup = GROUPS[0].id;
    let activeCapability = null;
    const expanded = {};
    let availability = {};
    let hostCurrent = false;
    let hostLoading = false;
    let hostStale = false;
    let hostDisconnected = true;
    let hostError = null;
    // Whether any host message has come. Before the first one the flags above
    // read as a disconnect, which the Readiness group does not say.
    let hostSeen = false;
    // The Readiness group's list, from the host state alone: the envelope's
    // checks and the setup actions it offers.
    let readinessChecks = [];
    let setupActions = [];
    // A setup action started from this page is under way: its buttons stay
    // disabled until the panel says the run ended or the host disconnects.
    let setupActionRunning = false;
    // The check a focus named, until the first draw of the group that holds
    // an envelope spends it.
    let pendingReadinessCheck = null;
    let settingTarget = null;

    for (const event of ['pointerdown', 'keydown', 'wheel', 'click']) {
      document.addEventListener(event, () => { settingTarget = null; }, true);
    }
    let daemonUrl = null;
    let query = '';
    // Which roles belong on the main slot — served by the daemon's role
    // catalog; the literal pair is only the fetch-failed fallback.
    let mustBeMain = [];
    function mustBeMainRoles() {
      return mustBeMain.length ? mustBeMain : ['assistant', 'orchestrator'];
    }

    // Candidate lists and presets belong to the provider that supplied them.
    let modelCandidates = [];
    let effortCandidates = [];
    let effortCandidatesByModel = {};
    let staffingPresets = [];
    let staffingPresetCurrent = null;
    let listProvider = null;
    let providerListsFailed = false;
    // The compatibility grades are keyed by member uid and depend on the
    // roster as well as the provider, as does the matching preset.
    let modelEffortResolution = {};
    let providerLabel = null;

    function applyProviderLists(message) {
      if ('modelCandidates' in message) { modelCandidates = message.modelCandidates; }
      if ('effortCandidates' in message) { effortCandidates = message.effortCandidates; }
      if ('effortCandidatesByModel' in message) { effortCandidatesByModel = message.effortCandidatesByModel; }
      if ('staffingPresets' in message) { staffingPresets = message.staffingPresets; }
      if ('staffingPresetCurrent' in message) { staffingPresetCurrent = message.staffingPresetCurrent; }
      if ('activeProvider' in message) { listProvider = message.activeProvider; }
      if ('modelEffortResolution' in message) { modelEffortResolution = message.modelEffortResolution; }
      if ('providerLabel' in message) { providerLabel = message.providerLabel; }
      if ('providerListsFailed' in message) { providerListsFailed = message.providerListsFailed; }

      if (listProvider != null && listProvider !== effective('provider')) {
        modelCandidates = [];
        effortCandidates = [];
        effortCandidatesByModel = {};
        staffingPresets = [];
        staffingPresetCurrent = null;
        listProvider = null;
        modelEffortResolution = {};
        providerLabel = null;
      }
      if (message.providerListsFailed === true) {
        staffingPresetCurrent = null;
        modelEffortResolution = {};
      }
    }

    window.addEventListener('message', function (event) {
      const message = event.data;
      if (message.type === 'provider-switch-ended' && providerSwitch && providerSwitch.requestId === message.requestId) {
        if (message.skipped) {
          providerSwitch = undefined;
          render();
        } else {
          providerSwitch.answered = true;
        }
        return;
      }
      if (message.type === 'settings-fast') {
        if ('resolved' in message) {
          resolved = message.resolved;
          if (resolved && providerSwitch?.answered) { providerSwitch = undefined; }
        }
        if ('stagedSettings' in message) { stagedSettings = message.stagedSettings; }
        if ('editToken' in message) {
          editToken = message.editToken;
          if (resolveRequest?.locked && resolveRequest.editToken !== editToken) {
            resolveRequest.locked = false;
            updateResolveButtons();
          }
        }
        if (Array.isArray(message.mustBeMain)) {
          mustBeMain = message.mustBeMain;
        }
        // Fast settings never touch availability, overrides, children,
        // identity, or host flags. Those belong exclusively to host messages.
        if (typeof message.daemonUrl === 'string') { daemonUrl = message.daemonUrl; }
        applyProviderLists(message);
        render();
        return;
      }
      if (message.type === 'host-loading' || message.type === 'host-result' || message.type === 'host-error') {
        hostCurrent = message.type === 'host-result' && message.hostCurrent === true;
        hostLoading = message.type === 'host-loading' && message.hostLoading === true;
        hostStale = message.hostStale === true;
        hostDisconnected = false;
        hostSeen = true;
        hostError = message.type === 'host-error' ? (message.message || 'Host availability is unavailable.') : null;
        if (Object.prototype.hasOwnProperty.call(message, 'availability')) { availability = message.availability || {}; }
        if (Object.prototype.hasOwnProperty.call(message, 'readinessChecks')) {
          readinessChecks = Array.isArray(message.readinessChecks) ? message.readinessChecks : [];
        }
        if (Object.prototype.hasOwnProperty.call(message, 'setupActions')) {
          setupActions = Array.isArray(message.setupActions) ? message.setupActions : [];
        }
        if (Object.prototype.hasOwnProperty.call(message, 'overrides')) {
          // The backend report is the source of truth for which capabilities are
          // override-able; attach each descriptor so the detail pane renders the
          // operating-mode control without the manifest hardcoding it.
          CAPABILITIES.forEach(function (cap) { cap.override = message.overrides[cap.id] || undefined; });
        }
        if (Object.prototype.hasOwnProperty.call(message, 'children')) {
          // Same pattern for composed children — the report names each parent's
          // children and their availability; the manifest does not hardcode them.
          CAPABILITIES.forEach(function (cap) { cap.children = message.children[cap.id] || undefined; });
        }
        if (Object.prototype.hasOwnProperty.call(message, 'identity')) {
          // Same pattern again for the git committer identity: only git carries a
          // block, so only git renders identity rows.
          CAPABILITIES.forEach(function (cap) { cap.identity = message.identity[cap.id] || undefined; });
        }
        if (Object.prototype.hasOwnProperty.call(message, 'environment')) {
          // And again for the project Python environment: only Python carries a
          // block, so only Python renders the Rebuild environment control.
          CAPABILITIES.forEach(function (cap) { cap.environment = message.environment[cap.id] || undefined; });
        }
        render();
        return;
      }
      if (message.type === 'resolve-ended' && resolveRequest && message.requestId === resolveRequest.requestId) {
        resolveRequest = undefined;
        updateResolveButtons();
        return;
      }
      if (message.type === 'host-disconnected') {
        resolveRequest = undefined;
        updateResolveButtons();
        hostCurrent = false;
        hostLoading = false;
        hostStale = false;
        hostDisconnected = true;
        hostError = null;
        hostSeen = true;
        availability = {};
        readinessChecks = [];
        setupActions = [];
        setupActionRunning = false;
        CAPABILITIES.forEach(function (cap) {
          cap.override = undefined;
          cap.children = undefined;
          cap.identity = undefined;
          cap.environment = undefined;
        });
        render();
        return;
      }
      if (message.type === 'readiness-action-ended') {
        setupActionRunning = false;
        render();
        return;
      }
      if (message.type === 'focus-setting') {
        const focused = document.activeElement;
        if (document.getElementById('rows').contains(focused) && focused.matches('input, select, textarea')) {
          focused.blur();
        }
        query = '';
        document.getElementById('search').value = '';
        pendingReadinessCheck = null;
        settingTarget = { name: message.name, group: message.group, capabilityId: message.capabilityId };
        render();
        return;
      }
      if (message.type === 'focus-readiness') {
        settingTarget = null;
        // Finish the active control edit before replacing the rows.
        const focused = document.activeElement;
        if (focused && focused !== document.body && typeof focused.blur === 'function') { focused.blur(); }
        activeGroup = 'readiness';
        activeCapability = null;
        query = '';
        document.getElementById('search').value = '';
        pendingReadinessCheck = typeof message.checkId === 'string' && message.checkId ? message.checkId : null;
        render();
      }
    });

    function esc(value) {
      return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
      });
    }
    function getByPath(obj, path) {
      let cur = obj;
      const parts = path.split('.');
      for (let i = 0; i < parts.length; i += 1) {
        if (cur == null || typeof cur !== 'object') { return undefined; }
        cur = cur[parts[i]];
      }
      return cur;
    }
    function capabilityOf(path) {
      if (path.indexOf('capabilities.') === 0) { return path.split('.')[1]; }
      return null;
    }
    function unavailableInfo(path) {
      const cap = capabilityOf(path);
      const info = cap ? availabilityFor(cap) : null;
      return info && info.available === false ? info : null;
    }
    function availabilityFor(capabilityId) {
      return Object.prototype.hasOwnProperty.call(availability, capabilityId)
        ? availability[capabilityId]
        : null;
    }
    function hostStateMessage() {
      if (hostDisconnected) {
        return 'Host availability is unknown because the OpenPhysics engine is disconnected.';
      }
      if (hostError) {
        return 'Host availability could not be refreshed: ' + String(hostError) +
          (hostStale ? ' Retained results are display-only.' : '');
      }
      if (hostLoading) {
        return hostStale
          ? 'Refreshing host availability. Retained results are display-only.'
          : 'Checking host availability.';
      }
      if (hostStale) {
        return 'Host availability is stale. Retained results are display-only.';
      }
      if (!hostCurrent) {
        return 'Host availability is unknown.';
      }
      return '';
    }
    function hostStateHtml(text) {
      const message = text === undefined ? hostStateMessage() : text;
      return message
        ? '<div class="host-state" role="status" aria-live="polite">' + esc(message) + '</div>'
        : '';
    }
    function layers() { return resolved && resolved.layers ? resolved.layers : {}; }
    function provenance(path) { return (resolved && resolved.provenance ? resolved.provenance : {})[path] || 'default'; }
    function effective(path) { return getByPath(resolved ? resolved.effective : null, path); }
    function layerValue(layerKey, path) {
      const value = getByPath(layers()[layerKey] || {}, path);
      return { set: value !== undefined, value: value };
    }
    function activeGroupSpec() {
      return GROUPS.filter(function (g) { return g.id === activeGroup; })[0] || GROUPS[0];
    }
    function fieldByPath(path) {
      for (let i = 0; i < GROUPS.length; i += 1) {
        const match = GROUPS[i].fields.filter(function (f) { return f.path === path; })[0];
        if (match) { return match; }
      }
      for (let j = 0; j < CAPABILITIES.length; j += 1) {
        const cm = capSearchFields(CAPABILITIES[j]).filter(function (f) { return f.path === path; })[0];
        if (cm) { return cm; }
      }
      return undefined;
    }
    function matchingFields(q) {
      const needle = q.toLowerCase();
      const out = [];
      const hit = function (field) {
        return field.label.toLowerCase().indexOf(needle) >= 0 || field.path.toLowerCase().indexOf(needle) >= 0;
      };
      GROUPS.forEach(function (group) {
        group.fields.forEach(function (field) {
          if (hit(field)) { out.push({ field: field, groupLabel: group.label }); }
        });
      });
      CAPABILITIES.forEach(function (cap) {
        capSearchFields(cap).forEach(function (field) {
          if (hit(field)) { out.push({ field: field, groupLabel: 'Capabilities · ' + cap.label }); }
        });
      });
      return out;
    }

    // An inert control renders disabled. The flag is threaded from rowHtml down
    // through stackHtml rather than applied by rewriting the generated markup:
    // a string replace of the first input tag reaches only that one input,
    // leaving an expanded row's layer inputs live and writable from a row that
    // presents as disabled. opts may carry a title explaining why.
    function controlMarkup(field, value, dataAttr, opts) {
      const settings = opts || {};
      const off = settings.inert
        ? ' disabled' + (settings.title ? ' title="' + esc(settings.title) + '"' : '')
        : '';
      if (field.type === 'bool') {
        return '<input type="checkbox" ' + dataAttr + off + (value ? ' checked' : '') + ' />';
      }
      if (field.type === 'enum') {
        const opts2 = (field.options || []).map(function (option) {
          return '<option value="' + esc(option) + '"' + (String(value) === String(option) ? ' selected' : '') + '>' + esc(option) + '</option>';
        }).join('');
        return '<select ' + dataAttr + off + '>' + opts2 + '</select>';
      }
      const inputType = field.type === 'number' ? 'number' : 'text';
      // A nullable field's null is "no bound", which reads as an empty box; the
      // generic esc() would print the word null into the input.
      const shown = (value === null || value === undefined) ? '' : value;
      return '<input type="' + inputType + '" ' + dataAttr + off + ' value="' + esc(shown) + '" />';
    }

    // Client-side mirror of service.assistant_orchestrator_shape: derive
    // split / joint / custom off the live staff list. Keep in lockstep with
    // deriveAssistantOrchestratorShape in vocabLabels.ts.
    function assistantOrchestratorShape() {
      const MAIN = mustBeMainRoles();
      const staff = (resolved && resolved.effective && resolved.effective.staff) || [];
      const mains = staff.filter(function (m) { return m && m.slot === 'main'; });
      const roleLists = mains.map(function (m) { return m.roles || []; });
      const flat = roleLists.reduce(function (a, r) { return a.concat(r); }, []);
      if (flat.some(function (role) { return MAIN.indexOf(role) === -1; })) { return 'custom'; }
      if (JSON.stringify(flat.slice().sort()) !== JSON.stringify(MAIN.slice().sort())) { return 'custom'; }
      if (mains.length === 1) { return 'joint'; }
      if (roleLists.every(function (r) { return r.length === 1; })) { return 'split'; }
      return 'custom';
    }

    // The non-AO roles a split/joint flip would strip off the main slot and demote
    // to their own subagents, in first-seen order (client-side mirror of the
    // demoted_roles walk in service.rewrite_main_staff). Naming for the confirm
    // prompt only — the daemon owns the actual rewrite.
    function assistantOrchestratorDemotions() {
      const MAIN = mustBeMainRoles();
      const staff = (resolved && resolved.effective && resolved.effective.staff) || [];
      const demoted = [];
      staff.forEach(function (m) {
        if (!m || m.slot !== 'main') { return; }
        (m.roles || []).forEach(function (role) {
          if (MAIN.indexOf(role) === -1 && demoted.indexOf(role) === -1) { demoted.push(role); }
        });
      });
      return demoted;
    }

    function assistantOrchestratorControl() {
      const shape = assistantOrchestratorShape();
      const opts = AO_MEMBERS.map(function (member) {
        return '<option value="' + esc(member) + '"' + (shape === member ? ' selected' : '') + '>' + esc(member) + '</option>';
      }).join('');
      // 'custom' is a read-only display state (an extra role rides a main): show it
      // as the current selection, but picking split/joint applies the canonical shape.
      const custom = shape === 'custom'
        ? '<option value="custom" selected disabled>custom (extra roles on a main)</option>'
        : '';
      return '<select data-assistant-orchestrator>' + custom + opts + '</select>';
    }

    function readValue(control, field) {
      const type = field.type;
      if (type === 'bool') { return control.checked; }
      if (type === 'number') {
        // An empty field means "no entry", not zero (Number('') === 0). Skip the
        // patch (callers guard on undefined) rather than silently writing 0, which
        // several knobs (ram_limit_mb) read as "no limit". Use the reset control
        // to unset a number back to its default. On a nullable field empty IS the
        // setting — null, no bound — so it writes rather than skipping.
        if (String(control.value).trim() === '') { return field.nullable ? null : undefined; }
        const num = Number(control.value);
        return Number.isNaN(num) ? undefined : num;
      }
      return control.value;
    }

    function stackHtml(field, opts) {
      const settings = opts || {};
      const path = field.path;
      const prov = provenance(path);
      const dflt = getByPath(layers().default || {}, path);
      const userL = layerValue('user', path);
      const projL = layerValue('project', path);
      const belowProject = userL.set ? userL.value : dflt;
      const rows = [
        { key: 'default', editable: false, set: true, value: dflt },
        { key: 'user', editable: true, set: userL.set, value: userL.set ? userL.value : dflt },
        { key: 'project', editable: true, set: projL.set, value: projL.set ? projL.value : belowProject },
      ];
      const body = rows.map(function (layer) {
        const applied = prov === layer.key;
        const valueMarkup = layer.editable
          ? controlMarkup(field, layer.value, 'data-layer="' + layer.key + '" data-lpath="' + esc(path) + '"', settings)
          : '<span class="layer-readonly">' + esc(layer.value) + '</span>';
        // An inert row's layer clears go off with its inputs: they write the same
        // path, so leaving them live would reopen the hole from the other side.
        const clear = layer.editable
          ? '<button class="iconbtn" data-clear="' + layer.key + '"' + (layer.set ? '' : ' hidden') +
            (settings.inert ? ' disabled' : '') + ' title="Clear this override">⟲</button>'
          : '<span></span>';
        return '<div class="layer' + (applied ? ' applied' : '') + (layer.editable && !layer.set ? ' inherits' : '') + '">' +
          '<span class="layer-name">' + layer.key + '</span>' +
          '<span class="layer-value">' + valueMarkup + '</span>' +
          '<span class="applied-mark">' + (applied ? 'applied' : '') + '</span>' +
          clear +
        '</div>';
      }).join('');
      return '<div class="stack-caption">Layers (install-default \\u2192 your global \\u2192 this project). The highlighted layer is what\\u2019s applied.</div>' + body;
    }

    // An inert row is non-writable throughout — control, layer-stack inputs, and
    // both clear paths — with opts.title explaining why. opts.grey adds the
    // unavailable styling, which not every inert row wants: a row inert only
    // while the host report loads reads as transient, not unavailable.
    // opts.applied replaces the value the row's own control shows when what is
    // in force is not what the cascade stores; the layer stack keeps showing
    // the stored values, which are what returns when the override lifts.
    function rowHtml(field, groupLabel, suppressUnavail, opts) {
      const settings = opts || {};
      const path = field.path;
      const help = field.help ? ' <span class="help muted">— ' + esc(field.help) + '</span>' : '';
      const tag = groupLabel ? '<span class="muted gtag">' + esc(groupLabel) + ' · </span>' : '';
      // The assistant/orchestrator control is a staffing rewrite, not a
      // config-cascade field: no provenance badge, scope layers, or reset.
      if (field.type === 'assistant_orchestrator') {
        return '<div class="row" data-path="' + esc(path) + '">' +
          '<div class="label">' + tag + esc(field.label) + help + '</div>' +
          '<div class="control">' + assistantOrchestratorControl() + '</div>' +
        '</div>';
      }
      if (field.type === 'string-list') {
        return stringListRowHtml(field, tag, help);
      }
      const prov = provenance(path);
      const overridden = prov !== 'default';
      const isOpen = Boolean(expanded[path]);
      // In the capability detail view the infobox carries the one unavailable
      // message, and the mode/path/field rows must stay crisply editable (they are
      // the fix), so per-row greying + ⚠ is suppressed there.
      const unavail = suppressUnavail ? null : unavailableInfo(path);
      return '<div class="row' + (overridden ? ' overridden' : '') +
        (unavail || settings.grey ? ' unavailable' : '') + '" data-path="' + esc(path) + '">' +
        '<div class="label">' + tag + esc(field.label) + help + '</div>' +
        '<div class="control">' +
          controlMarkup(
            field,
            settings.applied === undefined ? effective(path) : settings.applied,
            'data-field="' + esc(path) + '"',
            settings
          ) +
          (unavail ? '<span class="warn" title="' + esc(unavail.message) + '">⚠</span>' : '') +
          '<span class="badge" title="Where the applied value comes from">·' + esc(prov) + '</span>' +
          '<button class="iconbtn" data-reset' + (prov === 'project' ? '' : ' hidden') +
            (settings.inert ? ' disabled' : '') + ' title="Clear this project override">⟲</button>' +
          '<button class="expand" data-expand title="Show the layer stack">' + (isOpen ? '▾' : '▸') + '</button>' +
        '</div>' +
        (isOpen ? '<div class="stack">' + stackHtml(field, settings) + '</div>' : '') +
      '</div>';
    }

    // The autonomy leaves the Full-auto umbrella covers. It is a derived
    // overlay: every gate reads leaf OR full_auto, and the leaves keep their
    // stored values, so a leaf row under a raised umbrella shows what is in
    // force (checked) and takes no writes — the stored regime returns when the
    // umbrella goes off, which is what the row's layer stack still displays.
    const UMBRELLA_LEAVES = [
      'workflow.auto_target',
      'workflow.auto_guidance',
      'workflow.auto_node_edits',
      'workflow.auto_flag_clearing',
    ];
    function umbrellaOpts(field) {
      if (UMBRELLA_LEAVES.indexOf(field.path) === -1) { return undefined; }
      if (effective('workflow.full_auto') !== true) { return undefined; }
      return {
        inert: true,
        applied: true,
        title: 'Set by Full auto \\u2014 the stored value returns when Full auto is switched off.',
      };
    }

    function proposalCounts(homeOf) {
      const counts = new Map();
      for (const entry of stagedSettings) {
        const home = homeOf(entry);
        if (home != null) { counts.set(home, (counts.get(home) || 0) + 1); }
      }
      return counts;
    }

    function renderRail() {
      const counts = proposalCounts(entry => entry.group);
      document.getElementById('rail').innerHTML = GROUPS.map(function (group) {
        const cls = group.id === activeGroup ? ' class="active"' : '';
        const count = counts.get(group.id);
        const title = count === 1 ? '1 proposed change is waiting for you' : count + ' proposed changes are waiting for you';
        const pill = count ? ' <span class="pill" title="' + title + '">' + count + '</span>' : '';
        return '<button data-group="' + esc(group.id) + '"' + cls + '>' + esc(group.label) + pill + '</button>';
      }).join('');
      document.querySelectorAll('[data-group]').forEach(function (button) {
        button.onclick = function () {
          settingTarget = null;
          activeGroup = button.getAttribute('data-group');
          activeCapability = null;
          query = '';
          document.getElementById('search').value = '';
          pendingReadinessCheck = null;
          render();
        };
      });
    }

    function capabilityById(id) {
      return CAPABILITIES.filter(function (c) { return c.id === id; })[0] || null;
    }

    function capabilityCardId(id) {
      if (!id) { return null; }
      return capabilityById(id)?.id ??
        CAPABILITIES.find(cap => cap.children?.some(child => child.id === id))?.id ?? null;
    }

    // Capability fields that flow through the generic controlMarkup + search +
    // fieldByPath machinery (enable, operating_mode, and the extra numeric/bool
    // fields). The path/command file-selects and readonly lists are handled apart.
    function capSearchFields(cap) {
      const out = [{ path: cap.enablePath, label: cap.label + ' enabled', type: 'bool' }];
      if (cap.override) {
        out.push({ path: cap.override.modePath, label: cap.label + ' operating mode', type: 'enum', options: OPERATING_MODES });
      }
      (cap.fields || []).forEach(function (f) { out.push(f); });
      // The composed-child package toggles. They render a data-field checkbox
      // like every other setting, so bindRows binds them — and without an entry
      // here fieldByPath cannot type them, which makes bindRows drop the edit
      // and leaves each toggle a control that does nothing. Children arrive on
      // the backend report, not the manifest, so this list is built per render.
      (cap.children || []).forEach(function (child) {
        out.push({ path: child.enablePath, label: cap.label + ' \\u00b7 ' + child.label, type: 'bool' });
      });
      return out;
    }

    // An enabled capability carrying readiness notes is a third state, and the
    // collapsed card is the only place a user meets it. Colour alone does not
    // say so — charts-yellow beside charts-green reads as an off-shade green —
    // so the count is in the label and the messages are in the tooltip, which
    // is the whole content of the detail view's note list.
    function notesPill(notes) {
      const count = notes.length;
      const label = 'enabled \\u00b7 ' + count + (count === 1 ? ' note' : ' notes');
      return '<span class="pill state-warn" title="' + esc(notes.join(' \\u00b7 ')) + '">' +
        esc(label) + '</span>';
    }

    function capCardHtml(cap, proposedCount) {
      const enabled = effective(cap.enablePath) !== false;
      const info = availabilityFor(cap.id);
      const unavail = info && info.available === false;
      const inaccessible = unavail && info.message.includes(' could not be accessed (') &&
        readinessChecks.some(function (check) {
          return check.id === 'capability_' + cap.id + '_executable' &&
            check.status === 'blocking' && check.message === info.message;
        });
      const hasNotes = info && info.notes && info.notes.length;
      let pill, cls;
      if (inaccessible) {
        pill = '<span class="pill state-off" title="' + esc(info.message) + '">could not be accessed</span>';
        cls = ' unavail dim';
      }
      else if (!enabled) { pill = '<span class="pill state-off">off</span>'; cls = ' off dim'; }
      else if (!info) { pill = '<span class="pill state-unknown">availability unknown</span>'; cls = ' dim'; }
      else if (unavail) { pill = '<span class="pill state-off">not detected</span>'; cls = ' unavail dim'; }
      else if (!hostCurrent) { pill = '<span class="pill state-unknown">last checked</span>'; cls = ' dim'; }
      else if (hasNotes) { pill = notesPill(info.notes); cls = ''; }
      else { pill = '<span class="pill state-ok">enabled</span>'; cls = ''; }
      if (proposedCount) {
        pill += '<span class="pill">' + proposedCount + (proposedCount === 1 ? ' proposed change' : ' proposed changes') + '</span>';
      }
      return '<button class="cap-card' + cls + '" data-cap="' + esc(cap.id) + '">' +
        '<span class="accent"></span>' +
        '<span class="cap-main"><span class="cap-name">' + esc(cap.label) + '</span>' +
        '<span class="cap-blurb">' + esc(cap.blurb) + '</span></span>' +
        '<span class="cap-right">' + pill + '<span class="chevron">▸</span></span>' +
      '</button>';
    }

    function renderCapabilityList(rowsEl) {
      const counts = proposalCounts(entry => capabilityCardId(entry.capabilityId));
      rowsEl.innerHTML = hostStateHtml() + '<div class="cap-list">' +
        CAPABILITIES.map(cap => capCardHtml(cap, counts.get(cap.id))).join('') + '</div>';
      document.querySelectorAll('[data-cap]').forEach(function (card) {
        card.onclick = function () { activeCapability = card.getAttribute('data-cap'); render(); };
      });
    }

    function capabilityInfoBox(cap, info) {
      const known = info && typeof info.available === 'boolean';
      const warn = known && info.available === false;
      let body = '<div>' + esc(cap.blurb) + '</div>';
      if (!known) {
        body += '<div class="note">Host availability is unknown; no capability is assumed available.</div>';
      } else {
        if (warn) { body += '<div class="note">' + esc(info.message || 'Not available on this host.') + '</div>'; }
        (info.notes || []).forEach(function (n) { body += '<div class="note">' + esc(n) + '</div>'; });
      }
      return '<div class="infobox' + (warn ? ' warn' : '') + '">' + body + '</div>';
    }

    function enableRowHtml(cap, autoUnavail) {
      if (!autoUnavail) { return rowHtml({ path: cap.enablePath, label: 'Enable', type: 'bool' }, undefined, true); }
      // Auto mode with nothing detected: Enable is greyed and shown off. Setting a
      // binary or routing command below makes the capability available and
      // re-enables this toggle (the backend screens it out until then).
      return '<div class="row unavailable" data-path="' + esc(cap.enablePath) + '"><div class="label">Enable</div>' +
        '<div class="control"><input type="checkbox" disabled />' +
        '<span class="badge">unavailable until detected or overridden</span></div></div>';
    }

    function fileselectRowHtml(path, label, kind) {
      const prov = provenance(path);
      const raw = effective(path);
      const display = kind === 'command'
        ? (Array.isArray(raw) && raw.length ? raw.join(' ') : '')
        : (raw == null ? '' : String(raw));
      const shown = display ? esc(display) : '(not set)';
      return '<div class="row" data-path="' + esc(path) + '">' +
        '<div class="label">' + esc(label) + '</div>' +
        '<div class="control fileselect">' +
          '<span class="pathval' + (display ? '' : ' unset') + '" title="' + esc(display) + '">' + shown + '</span>' +
          '<button class="secondary" data-pick="' + esc(path) + '" data-kind="' + esc(kind) + '">Choose…</button>' +
          '<button class="iconbtn" data-reset' + (prov === 'project' ? '' : ' hidden') + ' title="Clear this project override">⟲</button>' +
          '<span class="badge" title="Where the applied value comes from">·' + esc(prov) + '</span>' +
        '</div></div>';
    }

    function modeSectionHtml(cap, mode, info) {
      const ov = cap.override;
      if (mode === 'binary') {
        return fileselectRowHtml(ov.binaryPath, ov.binaryLabel, 'binary');
      }
      if (mode === 'script') {
        return fileselectRowHtml(ov.commandPath, 'Routing command', 'command') +
          '<div class="readmore"><a data-readme>How command substitution works ↗</a></div>';
      }
      const hint = info && info.available === false ? ' ' + esc(info.message || '') : '';
      return '<div class="mode-note">Auto-detecting from PATH and standard install locations.' + hint + '</div>';
    }

    // Editable string-list control: add / edit / remove entries, each
    // mutation reposting the whole array through the standard project patch path.
    // Generic — backs the CAS trusted_library_dirs today, any array-valued
    // setting (e.g. the *_command argv overrides) tomorrow.
    function stringListRowHtml(field, tag, help) {
      const path = field.path;
      const prov = provenance(path);
      const raw = effective(path);
      const arr = Array.isArray(raw) ? raw : [];
      const items = arr.map(function (entry) {
        return '<div class="sl-item">' +
          '<input type="text" class="sl-input" data-sl-item value="' + esc(entry) + '" />' +
          '<button class="iconbtn" data-sl-remove title="Remove this entry">✕</button>' +
        '</div>';
      }).join('');
      return '<div class="row string-list' + (prov !== 'default' ? ' overridden' : '') + '" data-path="' + esc(path) + '">' +
        '<div class="label">' + tag + esc(field.label) + help + '</div>' +
        '<div class="control sl-control">' +
          '<div class="sl-items">' + items + '</div>' +
          '<div class="sl-actions">' +
            '<button class="secondary" data-sl-add>Add</button>' +
            '<button class="iconbtn" data-reset' + (prov === 'project' ? '' : ' hidden') + ' title="Clear this project override">⟲</button>' +
            '<span class="badge" title="Where the applied value comes from">·' + esc(prov) + '</span>' +
          '</div>' +
        '</div>' +
      '</div>';
    }

    // Composed-child toggles: one enable row per child, dimmed with a "not detected"
    // badge when the child is unavailable (its package is not present in the
    // parent's environment). The checkbox uses the same data-field write attribute
    // as every other setting, so bindRows persists it identically. The toggle stays
    // editable when unavailable so a user can pre-enable a package before installing.
    // The child-row control (Install-only), driven by installControl:
    //   install → Install button (provision into the venv / project env;
    //             fail-closed — offered only on a confident absent, never on a
    //             probe error)
    //   none    → no control; the badge reflects availability
    //   absent  → no control (unavailable + not installable); "not detected" badge
    function childControlHtml(child) {
      const active = child.active;
      if (child.installState === 'running') {
        // A worker is provisioning: keep the button visible but disabled so
        // the state survives panel reopen; completion refreshes via settings_changed.
        return '<button class="secondary" disabled>Installing…</button>' +
          '<span class="badge" title="Install in progress (may take minutes; Julia precompiles)">installing</span>';
      }
      if (child.installControl === 'install') {
        if (!hostCurrent) {
          return '<button class="secondary" disabled title="Host availability is still loading">Install…</button>' +
            '<span class="badge" title="Host availability is still loading">checking host…</span>';
        }
        return '<button class="secondary" data-install="' + esc(child.id) + '">Install…</button>' +
          '<span class="badge" title="Package not present; Install provisions it">not detected</span>';
      }
      // 'none' / 'absent': no control; badge reflects availability.
      return active
        ? '<span class="badge state-ok" title="Package available in its environment">available</span>'
        : '<span class="badge" title="Not present">not detected</span>';
    }

    // The project Python environment's own control, beside the package Install
    // buttons and never folded into one: Install returns early for an
    // environment that resolves, and that early return is what protects the
    // packages already in it. This rebuilds the environment on its intended
    // base build and reinstalls what it held.
    function environmentRebuildHtml(cap) {
      const environment = cap.environment;
      if (!environment || !environment.rebuildable) { return ''; }
      let control;
      if (environment.rebuildState === 'running') {
        // Keep the button visible but disabled so the state survives a panel
        // reopen; completion refreshes over settings_changed.
        control = '<button class="secondary" disabled>Rebuilding\u2026</button>' +
          '<span class="badge" title="Rebuild in progress">rebuilding</span>';
      } else {
        control = '<button class="secondary" data-rebuild-environment>Rebuild environment</button>';
      }
      const note = environment.rebuildState && environment.rebuildState !== 'running'
        ? '<p class="' + (environment.rebuildState === 'failed' ? 'error' : 'muted') + '">' +
          esc(environment.rebuildMessage) + '</p>'
        : '';
      return '<div class="subsection"><div class="subsection-title">Environment</div>' +
        '<div class="row"><div class="label">Project environment</div>' +
        '<div class="control">' + control + '</div></div>' +
        '<p class="muted">Rebuilding the project\u2019s Python environment on its ' +
        'intended base build reinstalls the packages it holds.</p>' + note +
        '</div>';
    }

    function childTogglesHtml(cap) {
      const children = cap.children || [];
      if (!children.length) { return ''; }
      let html = '<div class="subsection"><div class="subsection-title">Packages</div>';
      children.forEach(function (child) {
        const enabled = effective(child.enablePath) !== false;
        html += '<div class="row' + (child.active ? '' : ' dim') + '" data-path="' + esc(child.enablePath) + '">' +
          '<div class="label">' + esc(child.label) + '</div>' +
          '<div class="control">' +
            '<input type="checkbox" data-field="' + esc(child.enablePath) + '"' + (enabled ? ' checked' : '') + ' />' +
            childControlHtml(child) +
          '</div></div>';
        if (child.installState === 'failed' && child.installMessage) {
          // A finished Install job that failed: the worker parked its message
          // for this row; the Install button above is live again for a retry.
          html += '<div class="note warn">' + esc(child.installMessage) + '</div>';
        }
        if (child.envProbeError) {
          // Dead-cell guard: the package-environment probe errors every time —
          // active fails open but Install stays fail-closed hidden, so surface the note
          // instead of a silent dead cell. Python-family: a broken .venv interpreter;
          // Julia-family: an unreadable Project.toml.
          html += '<div class="note warn">The package environment could not be probed (broken <code>.venv</code> or unreadable <code>Project.toml</code>). Repair or recreate it.</div>';
        }
      });
      html += '</div>';
      return html;
    }

    // Why a typed identity may never reach git config. apply_committer_identity
    // refuses to write in two topologies the panel otherwise says nothing about:
    // a linked worktree (shared), whose --local config every sibling worktree
    // reads, and a project inside someone else's checkout (enclosing).
    //
    // The four scope values are matched explicitly, with no catch-all branch.
    // This module has lost the relationship between two facts three times while
    // keeping the facts themselves, each time by reducing this taxonomy to a
    // boolean — so a value added later is reported at the normalization below
    // rather than falling silently into a branch written for a different case.
    //
    // The fields stay editable throughout: the setting is durable config that
    // takes effect if the project later moves out of the worktree.
    function identityScopeNoteHtml(id, inert) {
      const note = function (text) {
        return '<div class="mode-note">' + esc(text) + '</div>';
      };
      // Normalize before matching, on the same fail-closed rule identityFromReport
      // applies: anything outside the taxonomy is not an answer about where a
      // write lands. Reaching this means a value was added upstream and not
      // handled here, so it is reported rather than absorbed — but the panel
      // still renders, because blanking the whole Settings view over an
      // unrecognized string would be the worse failure.
      let scope = id.writeScope;
      if (IDENTITY_WRITE_SCOPES.indexOf(scope) < 0) {
        vscode.postMessage({ type: 'client-defect', detail: 'unhandled identity write scope: ' + String(scope) });
        scope = 'unknown';
      }
      if (scope === 'own') {
        // This project's own private config. The write lands; nothing to explain.
        return '';
      }
      if (scope === 'shared') {
        return note('This project is a linked worktree; its git identity is shared with the main worktree and set there.');
      }
      if (scope === 'enclosing') {
        // Accurate only while the project values are the ones being applied. With
        // the global identity in force nothing is written here at all, so the
        // note would claim a write that is not happening.
        if (inert) { return ''; }
        return note('This project sits inside another git repository. A name and email set here go into that repository\\u2019s own config.');
      }
      if (scope === 'unknown') {
        // Two cases share this value. When git could not run at all,
        // inheritablePresent is null and the capability infobox already says so —
        // a second notice would only repeat it. When git ran but could not
        // classify the repository (a corrupt repo, a permissions failure),
        // nothing else in the UI says anything, and that silence is the bug this
        // closes.
        if (id.inheritablePresent === null) { return ''; }
        return note('OpenPhysics could not determine where this project\\u2019s git identity would be written, so it will not write one. Check that the repository is readable.');
      }
      // No catch-all: the four members are matched above and the normalization
      // guarantees scope is one of them, so control never arrives here. A value
      // added to the taxonomy without a branch of its own fails at the
      // normalization above instead of falling into a branch written for a
      // different case.
      return '';
    }

    // Git's committer-identity rows. Rendered apart from the generic field
    // machinery because two of the three controls are gated on backend state
    // rather than on their own value: the toggle is offerable only when the host
    // resolves an identity to inherit, and the name/email fields are inert while
    // the toggle is on (the flag wins — they are kept, not applied).
    function gitIdentityHtml(cap) {
      const id = cap.identity;
      if (!id) { return ''; }
      const usingGlobal = effective('capabilities.git.use_global_identity') !== false;
      // Unknown (null) blocks the toggle like a confident absence does: without
      // running git we cannot verify a host identity, and running the macOS stub
      // raises the developer-tools dialog.
      const canInherit = id.inheritablePresent === true;
      let html = '<div class="subsection"><div class="subsection-title">Committer identity</div>';
      if (canInherit) {
        // Keep the retained identity display, but host-derived actions are
        // display-only until a current coordinator result is available.
        html += rowHtml({
          path: 'capabilities.git.use_global_identity',
          label: 'Use global git identity',
          type: 'bool',
          help: 'Commit as the name and email configured on this machine. Off: use the project-specific values below.',
        }, undefined, true, hostCurrent ? undefined : { inert: true, title: 'Host availability is still loading' });
      } else {
        const why = id.inheritablePresent === false
          ? 'no global identity on this machine'
          : 'unavailable until git is detected';
        html += '<div class="row unavailable" data-path="capabilities.git.use_global_identity"><div class="label">Use global git identity</div>' +
          '<div class="control"><input type="checkbox" disabled />' +
          '<span class="badge">' + esc(why) + '</span></div></div>';
      }
      // Rendered through the shared row so the control, reset and provenance badge
      // behave as everywhere else; only the inert state is git-specific. Inert =
      // the flag is in force, so the values are remembered but not applied.
      // This is the *effective* mode, the same join apply_committer_identity
      // makes — the raw flag can stand true on a host with nothing to inherit.
      const inert = canInherit && usingGlobal;
      html += identityScopeNoteHtml(id, inert);
      ['capabilities.git.user_name', 'capabilities.git.user_email'].forEach(function (path) {
        const field = fieldByPath(path);
        if (!field) { return; }
        html += rowHtml(field, undefined, true, inert
          ? { inert: true, grey: true, title: 'The global git identity is in force; this value is kept, not applied.' }
          : undefined);
      });
      if (id.effectiveName || id.effectiveEmail) {
        html += '<div class="mode-note">Commits are authored as ' +
          esc(id.effectiveName || '(no name)') + ' &lt;' + esc(id.effectiveEmail || '(no email)') + '&gt;.</div>';
      }
      html += '</div>';
      return html;
    }

    function renderCapabilityDetail(rowsEl, cap) {
      // Host data can be absent on a cold, loading, errored, or disconnected
      // panel. Absence is explicitly unknown; never manufacture available:true.
      const info = availabilityFor(cap.id);
      const mode = cap.override ? String(effective(cap.override.modePath) || 'auto') : 'auto';
      // Force Enable off only when an override is the recovery path (auto found
      // nothing, but a binary/command can fix it below). Override-less capabilities
      // (git, literature) keep an editable toggle — disabling it would be a
      // dead-end, and the infobox already names the install fix.
      const autoUnavail = Boolean(cap.override) && mode === 'auto' && info && info.available === false;
      let html = '<div class="breadcrumb"><a data-bc>Settings ▸ Capabilities</a> ▸ ' + esc(cap.label) + '</div>';
      html += hostStateHtml();
      html += capabilityInfoBox(cap, info);
      html += enableRowHtml(cap, autoUnavail);
      if (cap.override) {
        html += rowHtml({ path: cap.override.modePath, label: 'Operating mode', type: 'enum', options: OPERATING_MODES }, undefined, true);
        html += modeSectionHtml(cap, mode, info);
      }
      // The identity fields are declared on the manifest (so fieldByPath can type
      // them for the patch) but rendered by gitIdentityHtml, which adds the
      // availability and inert-while-inherited states. Skip them here so they do
      // not render twice.
      // Git identity controls are host-derived. Never let their manifest fields
      // fall back through the generic renderer when a cold/scope-transition
      // host frame has cleared identity data; that would recreate an actionable
      // "Use global" checkbox from an unknown host state.
      const identityPaths = cap.id === 'git'
        ? ['capabilities.git.use_global_identity', 'capabilities.git.user_name', 'capabilities.git.user_email']
        : [];
      (cap.fields || []).forEach(function (f) {
        if (identityPaths.indexOf(f.path) >= 0) { return; }
        html += rowHtml(f, undefined, true);
      });
      html += gitIdentityHtml(cap);
      html += childTogglesHtml(cap);
      html += environmentRebuildHtml(cap);
      rowsEl.innerHTML = html;
      bindRows();
      document.querySelectorAll('[data-bc]').forEach(function (a) {
        a.onclick = function () { activeCapability = null; render(); };
      });
      document.querySelectorAll('[data-pick]').forEach(function (btn) {
        btn.onclick = function () {
          vscode.postMessage({ type: 'pick_file', path: btn.getAttribute('data-pick'), kind: btn.getAttribute('data-kind') });
        };
      });
      document.querySelectorAll('[data-readme]').forEach(function (a) {
        a.onclick = function () { vscode.postMessage({ type: 'open_readme' }); };
      });
      document.querySelectorAll('[data-install]').forEach(function (btn) {
        btn.onclick = function () {
          const id = btn.getAttribute('data-install');
          btn.disabled = true;
          btn.textContent = 'Installing…';
          vscode.postMessage({ type: 'install_capability', capabilityId: id });
        };
      });
      document.querySelectorAll('[data-rebuild-environment]').forEach(function (btn) {
        btn.onclick = function () {
          btn.disabled = true;
          btn.textContent = 'Rebuilding\u2026';
          vscode.postMessage({ type: 'rebuild_environment' });
        };
      });
    }

    function resolveTarget() {
      if (!settingTarget) { return; }
      if (settingTarget.expiresAt !== undefined && Date.now() >= settingTarget.expiresAt) {
        settingTarget = null;
        return;
      }
      activeGroup = settingTarget.group;
      activeCapability = capabilityCardId(settingTarget.capabilityId);
    }

    function scrollToTarget(rowsEl) {
      if (!resolved || !settingTarget) { return; }
      settingTarget.expiresAt ??= Date.now() + 3000;
      const name = settingTarget.name;
      const row = Array.from(rowsEl.querySelectorAll('[data-path]')).find(el => el.dataset.path === name);
      const target = row ??
        Array.from(rowsEl.querySelectorAll('[data-staged-name]')).find(el => el.dataset.stagedName === name);
      target?.scrollIntoView?.({ block: 'center' });
    }

    function render() {
      resolveTarget();
      renderRail();
      const rowsEl = document.getElementById('rows');
      renderView(rowsEl);
      mountStagedSettings(rowsEl);
      scrollToTarget(rowsEl);
    }

    function renderView(rowsEl) {
      const titleEl = document.getElementById('group-title');
      const helpEl = document.getElementById('group-help');
      const actions = document.getElementById('group-actions');
      if (query) {
        titleEl.textContent = 'Search';
        actions.innerHTML = '';
        if (!resolved) { helpEl.textContent = ''; rowsEl.innerHTML = '<p class="muted">Loading…</p>'; return; }
        const matches = matchingFields(query);
        helpEl.textContent = matches.length + ' result' + (matches.length === 1 ? '' : 's') + ' across all groups.';
        rowsEl.innerHTML = matches.length
          ? matches.map(function (x) { return rowHtml(x.field, x.groupLabel, false, umbrellaOpts(x.field)); }).join('')
          : '<p class="muted">No settings match.</p>';
        bindRows();
        return;
      }
      const group = activeGroupSpec();
      titleEl.textContent = group.label;
      helpEl.textContent = group.help || '';
      if (group.id === 'capabilities' || group.id === 'readiness') {
        actions.innerHTML = '<button class="secondary" id="rescan" title="Re-probe the host for capability availability">Re-scan environment</button>';
        document.getElementById('rescan').onclick = function () { vscode.postMessage({ type: 'rescan' }); };
      } else if (group.id === 'diagnostics') {
        actions.innerHTML = '<button class="secondary" id="refresh-all" title="Re-sync OpenPhysics: re-poll the engine and refresh all open panels.">Refresh</button>'
          + '<button class="secondary" id="restart-daemon" title="Restart the background OpenPhysics engine for this workspace (debug).">Restart engine</button>'
          + '<button class="secondary" id="stop-daemon" title="Stop the background OpenPhysics engine for this workspace until you start it again.">Stop engine</button>';
        document.getElementById('refresh-all').onclick = function () { vscode.postMessage({ type: 'refresh-all' }); };
        document.getElementById('restart-daemon').onclick = function () { vscode.postMessage({ type: 'restart-daemon' }); };
        document.getElementById('stop-daemon').onclick = function () { vscode.postMessage({ type: 'stop-daemon' }); };
      } else {
        actions.innerHTML = '';
      }
      // Drawn from the host state alone, so it does not wait for the settings read.
      if (group.id === 'readiness') { renderReadiness(rowsEl); return; }
      if (!resolved) { rowsEl.innerHTML = '<p class="muted">Loading…</p>'; return; }
      if (group.id === 'staffing') { renderStaffing(rowsEl); return; }
      if (group.id === 'capabilities') {
        if (activeCapability) {
          const cap = capabilityById(activeCapability);
          if (cap) { helpEl.textContent = ''; renderCapabilityDetail(rowsEl, cap); return; }
          activeCapability = null;
        }
        renderCapabilityList(rowsEl);
        return;
      }
      if (!group.fields.length) { rowsEl.innerHTML = '<p class="muted">No settings in this group yet.</p>'; return; }
      let openSection = '';
      let html = group.fields.map(function (f) {
        const section = f.section || '';
        const heading = section && section !== openSection
          ? '<div class="subsection">' + esc(section) + '</div>'
          : '';
        openSection = section;
        return heading + rowHtml(f, undefined, false, umbrellaOpts(f));
      }).join('');
      if (group.id === 'diagnostics') { html += daemonInfoHtml(); }
      rowsEl.innerHTML = html;
      bindRows();
    }

    // The Readiness group. Its list shows while the host state is current, and
    // while it is stale with a result kept (its buttons disabled then); in
    // every other state the host's sentence stands alone. Before any host
    // message the sentence is a first load's.
    function readinessListShown() {
      return !hostDisconnected && (hostCurrent || hostStale);
    }

    // What the group last wrote into the rows, and the nodes it wrote: a draw
    // of exactly that markup into rows that still hold those nodes writes
    // nothing, so a selection and the focused element survive it.
    let readinessDrawnHtml = null;
    let readinessDrawnFirst = null;
    let readinessDrawnCount = -1;

    // The row of the group whose data-check is the given id, compared over
    // the attribute so no selector is built from a served id.
    function readinessRowFor(rowsEl, checkId) {
      return Array.prototype.filter.call(rowsEl.querySelectorAll('[data-check]'), function (el) {
        return el.getAttribute('data-check') === checkId;
      })[0] || null;
    }

    // The check whose row or button holds the keyboard focus, if the group's.
    function readinessFocusedCheck(rowsEl) {
      const active = document.activeElement;
      if (!active || active === document.body || !rowsEl.contains(active)) { return null; }
      const row = active.closest('[data-check]');
      return row ? row.getAttribute('data-check') : null;
    }

    // The focus goes to the check's button where it is live, else its row.
    function focusReadinessCheck(row) {
      const button = row.querySelector('[data-setup-action]');
      const target = button && !button.disabled ? button : row;
      if (typeof target.focus === 'function') { target.focus({ preventScroll: true }); }
    }

    function renderReadiness(rowsEl) {
      const sentence = hostSeen ? hostStateMessage() : 'Checking host availability.';
      const shown = readinessListShown();
      const html = hostStateHtml(sentence) + (shown ? readinessListHtml() : '');
      const unchanged = html === readinessDrawnHtml
        && rowsEl.firstChild === readinessDrawnFirst
        && rowsEl.childNodes.length === readinessDrawnCount;
      if (!unchanged) {
        const kept = readinessFocusedCheck(rowsEl);
        rowsEl.innerHTML = html;
        readinessDrawnHtml = html;
        readinessDrawnFirst = rowsEl.firstChild;
        readinessDrawnCount = rowsEl.childNodes.length;
        const keptRow = kept === null ? null : readinessRowFor(rowsEl, kept);
        if (keptRow) { focusReadinessCheck(keptRow); }
      }
      if (shown && hostCurrent && pendingReadinessCheck !== null) {
        // Spent at the first draw of a current list, whether or not it holds
        // the check; a stale list is drawn and the check stays pending.
        const wanted = pendingReadinessCheck;
        pendingReadinessCheck = null;
        const row = readinessRowFor(rowsEl, wanted);
        if (row) {
          if (typeof row.scrollIntoView === 'function') { row.scrollIntoView({ block: 'center' }); }
          if (typeof row.focus === 'function') { row.focus({ preventScroll: true }); }
        }
      }
      rowsEl.querySelectorAll('[data-setup-action]').forEach(function (btn) {
        btn.onclick = function () {
          setupActionRunning = true;
          vscode.postMessage({ type: 'readiness-run-action', actionId: btn.getAttribute('data-setup-action') });
          render();
          rowsEl.querySelectorAll('[data-setup-action]').forEach(function (other) { other.disabled = true; });
        };
      });
    }

    function readinessListHtml() {
      const offered = Object.create(null);
      setupActions.forEach(function (action) {
        if (action && typeof action === 'object' && typeof action.id === 'string') { offered[action.id] = action; }
      });
      const byStatus = {};
      READINESS_ORDER.forEach(function (status) { byStatus[status] = []; });
      readinessChecks.forEach(function (check) {
        if (!check || typeof check !== 'object' || Array.isArray(check)) { return; }
        const status = Object.prototype.hasOwnProperty.call(byStatus, check.status) ? check.status : 'unknown';
        byStatus[status].push(check);
      });
      let position = 0;
      return READINESS_ORDER.map(function (status) {
        const checks = byStatus[status];
        if (!checks.length) { return ''; }
        return '<div class="readiness-heading" role="heading" aria-level="3" data-status="' + esc(status) + '">' + esc(READINESS_HEADINGS[status]) + '</div>' +
          '<div class="readiness-list" role="list">' +
          checks.map(function (check) { position += 1; return readinessRowHtml(check, offered, position); }).join('') +
          '</div>';
      }).join('');
    }

    function readinessRowHtml(check, offered, position) {
      const remedy = typeof check.remedy === 'string' && check.remedy ? check.remedy : '';
      const action = typeof check.setup_action_id === 'string' && Object.prototype.hasOwnProperty.call(offered, check.setup_action_id)
        ? offered[check.setup_action_id]
        : null;
      const live = hostCurrent && !setupActionRunning;
      const labelId = 'readiness-label-' + position;
      return '<div class="readiness-row" role="listitem" tabindex="-1" data-check="' + esc(check.id) + '">' +
        '<div class="readiness-label" id="' + labelId + '">' + esc(check.label) + '</div>' +
        '<p class="readiness-text readiness-message">' + esc(check.message) + '</p>' +
        (remedy ? '<p class="readiness-text readiness-remedy">' + esc(remedy) + '</p>' : '') +
        (action
          ? '<div class="readiness-actions"><button class="secondary" data-setup-action="' + esc(action.id) + '"' +
            ' aria-describedby="' + labelId + '"' +
            (live ? '' : ' disabled') + '>' + esc(action.label) + '</button></div>'
          : '') +
      '</div>';
    }

    function daemonInfoHtml() {
      const url = daemonUrl ? esc(daemonUrl) : '—';
      return '<div class="row"><div class="label">Engine endpoint <span class="muted">· the local HTTP address the extension talks to</span></div>' +
        '<div class="control"><span class="muted">' + url + '</span></div></div>';
    }

    function updateResolveButtons() {
      document.querySelectorAll('[data-pending]').forEach(button => {
        button.disabled = resolveRequest?.locked === true;
      });
    }

    function proposalBlock(entry, className = 'pending-edit') {
      const block = document.createElement('div');
      block.className = className;
      block.dataset.stagedKey = entry.key;
      block.dataset.stagedName = entry.name;
      if (editToken !== null) { block.dataset.editToken = editToken; }
      return block;
    }

    function proposalActions(block) {
      const actions = document.createElement('div');
      actions.className = 'actions';
      for (const accept of [true, false]) {
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.pending = accept ? 'accept' : 'reject';
        button.textContent = accept ? 'Accept' : 'Reject';
        if (!accept) { button.className = 'secondary'; }
        button.disabled = resolveRequest?.locked === true;
        button.onclick = () => {
          if (resolveRequest?.locked) { return; }
          const editToken = block.getAttribute('data-edit-token');
          const requestId = pageId + ':' + (++requestSequence);
          resolveRequest = { editToken, requestId, locked: true };
          updateResolveButtons();
          vscode.postMessage({
            type: 'resolve-pending-edit', accept, editToken, paths: [block.dataset.stagedKey], requestId
          });
        };
        actions.append(button);
      }
      block.append(actions);
    }

    function proposalValue(entry, tag) {
      const value = document.createElement(tag);
      value.className = 'pending-edit-value';
      value.textContent = entry.text;
      if (!entry.literal) { OPSmartField.renderTexInto(value, entry.text); }
      return value;
    }

    function listedInView(entry) {
      if (query || activeGroup === 'staffing' || entry.group !== activeGroup) { return false; }
      return activeGroup !== 'capabilities' || capabilityCardId(entry.capabilityId) === activeCapability;
    }

    function mountStagedSettings(rowsEl) {
      if (!resolved || !stagedSettings.length) { return; }
      const rows = new Map(Array.from(rowsEl.querySelectorAll('[data-path]'), row => [row.dataset.path, row]));
      let listed;
      for (const entry of stagedSettings) {
        try {
          if (entry.name === 'staff') {
            if (!query && activeGroup === 'staffing') {
              rows.get('assistant_orchestrator').after(pendingStaffBlock(entry));
            }
          } else if (rows.has(entry.name)) {
            const block = proposalBlock(entry);
            block.append('An agent proposes ', proposalValue(entry, 'b'), '. Not in effect until you accept.');
            proposalActions(block);
            rows.get(entry.name).append(block);
          } else if (listedInView(entry)) {
            const line = proposalBlock(entry, 'pending-edit-row');
            const name = document.createElement('code');
            name.textContent = entry.name;
            line.append(name, ': ', proposalValue(entry, 'span'));
            proposalActions(line);
            if (!listed) {
              listed = document.createElement('div');
              listed.className = 'pending-edit';
              listed.textContent = 'An agent proposes changes to settings this page does not list. Not in effect until you accept.';
              rowsEl.prepend(listed);
            }
            listed.append(line);
          }
        } catch (error) {
          vscode.postMessage({ type: 'client-defect', detail: String(error) });
        }
      }
    }

    // One row per member the patch names, with each field shown as current → proposed.
    function pendingStaffBlock(entry) {
      const patch = entry.staff;
      if (!patch || typeof patch !== 'object' || Array.isArray(patch)) {
        throw new TypeError(entry.name);
      }
      const staff = effective('staff') || [];
      const rows = Object.keys(patch).sort().map(function (key) {
        const member = staffMemberByKey(staff, key);
        const current = member || {};
        const proposed = patch[key] || {};
        const parts = Object.keys(proposed).sort().map(function (name) {
          return name + ' ' + staffValueLabel(current[name]) + ' → ' + staffValueLabel(proposed[name]);
        });
        const title = member
          ? (member.slot || 'member') + ' · ' + (member.roles || []).join(', ')
          : key;
        return '<div class="pending-edit-row"><b>' + esc(title) + '</b>: ' + esc(parts.join(', ')) + '</div>';
      }).join('');
      const block = proposalBlock(entry);
      block.innerHTML =
        '<div class="pending-edit-head">An agent proposes these staffing changes. They are not in effect until you accept.</div>' + rows;
      proposalActions(block);
      return block;
    }

    // The patch addresses a member by its role-set key, which the backend
    // matches as a set; the roster row is found the same way.
    function staffMemberByKey(staff, key) {
      const wanted = String(key).split('--').filter(Boolean).sort().join('--');
      return staff.filter(function (m) {
        return (m.roles || []).slice().sort().join('--') === wanted;
      })[0] || null;
    }

    function staffValueLabel(value) {
      return (value === null || value === undefined || value === '') ? 'inherit' : String(value);
    }

    function updateStaffingControls() {
      document.querySelectorAll('#rows [data-staff], #rows [data-staff-select], #rows [data-staff-preset]').forEach(control => {
        control.disabled = providerSwitch !== undefined;
      });
    }

    function renderStaffing(rowsEl) {
      const staff = effective('staff') || [];
      const fields = activeGroupSpec().fields.map(field => rowHtml(field)).join('');
      const listsNote = providerListsFailed && listProvider == null
        ? "<p class='muted'>Your provider's model and preset lists could not be loaded.</p>"
        : '';
      const modelNote = modelCandidates.length && staff.some(function (m) { return m.slot !== 'main'; })
        ? '<p class="muted">Select a model from the dropdown list or select <em>Other…</em> to write any model string your provider accepts.</p>'
        : '';
      if (!staff.length) {
        rowsEl.innerHTML = fields + listsNote + '<p class="muted">No staff configured.</p>';
        bindRows();
        return;
      }
      // A preset applies a whole layout in one write; the select reflects the
      // preset the roster matches, and "custom" once any row departs from it.
      const presetLine = staffingPresets.length && staff.some(function (m) { return m.slot !== 'main'; })
        ? '<div class="row"><div class="label">preset</div><div class="control">' +
          '<select data-staff-preset>' +
          '<option value=""' + (staffingPresetCurrent ? '' : ' selected') + '>custom</option>' +
          staffingPresets.map(function (p) {
            return '<option value="' + esc(p.id) + '"' + (p.id === staffingPresetCurrent ? ' selected' : '') +
              (p.description ? ' title="' + esc(p.description) + '"' : '') + '>' + esc(p.label || p.id) + '</option>';
          }).join('') +
          '</select> <span class="muted">sets every subagent row at once; the main row is never touched.</span>' +
          '</div></div>'
        : '';
      rowsEl.innerHTML =
        fields + listsNote + presetLine + modelNote + staff.map(staffRowHtml).join('');
      bindRows();
      updateStaffingControls();
      // The key to the chips shows only where a chip does.
      if (rowsEl.querySelector('[data-compat]')) {
        rowsEl.insertAdjacentHTML('beforeend',
          '<p class="muted">A chip says how this harness treats the value. A row with no chip is honoured exactly.</p>');
      }
      const presetSelect = rowsEl.querySelector('[data-staff-preset]');
      if (presetSelect) {
        presetSelect.onchange = function () {
          if (presetSelect.disabled || !presetSelect.value) { return; }
          vscode.postMessage({ type: 'staff-preset', preset: presetSelect.value });
        };
      }
      // One member, one field: the patch carries the edit and nothing else, so
      // two commits made before the first refresh lands cannot overwrite each
      // other. The member is addressed by its role-set key (the backend matches
      // it as a set, order-insensitively) because that is the key the staffing
      // patch is written in. The cached roster takes the same field at once —
      // the next render must show the edit without waiting for settings-fast.
      function commitStaff(uid, field, value) {
        const member = ((resolved.effective && resolved.effective.staff) || []).filter(function (m) {
          return String(m.uid) === String(uid);
        })[0];
        if (!member) { return; }
        member[field] = value;
        const patch = {};
        patch[(member.roles || []).join('--')] = { [field]: value };
        vscode.postMessage({ type: 'staff-patch', patch: patch });
      }
      document.querySelectorAll('[data-staff]').forEach(function (input) {
        input.onchange = function () {
          if (input.disabled) { return; }
          const uid = input.closest('[data-uid]').getAttribute('data-uid');
          const field = input.getAttribute('data-staff');
          const raw = input.value.trim();
          commitStaff(uid, field, raw === '' ? null : raw);
          // The effort list depends on the model where the provider lists
          // efforts per model, so a model edit re-renders the rows at once.
          if (field === 'model') { render(); }
        };
      });
      // A dimension dropdown posts its selection directly, except "Other…", which
      // reveals its sibling text input (the actual value channel) and waits for it.
      document.querySelectorAll('[data-staff-select]').forEach(function (select) {
        select.onchange = function () {
          if (select.disabled) { return; }
          const field = select.getAttribute('data-staff-select');
          const row = select.closest('[data-uid]');
          const other = row.querySelector('[data-staff-other="' + field + '"]');
          if (select.value === '__other__') {
            if (other) { other.style.display = ''; other.focus(); }
            return;
          }
          if (other) { other.style.display = 'none'; other.value = ''; }
          const uid = row.getAttribute('data-uid');
          commitStaff(uid, field, select.value === '' ? null : select.value);
          if (field === 'model') { render(); }
        };
      });
    }

    // Render one staff-member dimension (model or effort) as a dropdown when the
    // provider advertises candidates, else fall back. The rules:
    //  - candidates present: <select> of (defaultLabel→"" , candidates, an "Other…"
    //    entry) plus a text input revealed when the stored value is off-list or the
    //    user picks "Other…". The default option carries value="" so the existing
    //    data-staff loop maps it to null (== inherit / provider default).
    //  - candidates empty: the text input, stored value or not. Model is this
    //    case on every provider: the value reaches the harness verbatim, so free
    //    text is the whole surface where there is no list. Effort reaches it only
    //    with a stored value (staffRowHtml), which the input shows and clears.
    // allowOther governs the free-text escape hatch. Model is an open,
    // provider-extensible id space (Claude accepts any versioned id), so it gets
    // "Other…". Effort is a closed enum — no off-list value is valid — so it does
    // not; a legacy off-list effort still shows as a selected extra option (so the
    // user can see and correct it) but no free-text input is offered. Where the
    // provider lists efforts per model, the effort list is the row's model's
    // (staffEffortCandidates), so an effort a model refuses is never offered.
    function staffDimControl(field, value, candidates, defaultLabel, allowOther) {
      const stored = value == null ? '' : String(value);
      const list = candidates || [];
      if (!list.length) {
        return '<input type="text" data-staff="' + field + '" value="' + esc(stored) + '" placeholder="' + esc(defaultLabel) + '" />';
      }
      const known = stored !== '' && list.indexOf(stored) !== -1;
      const isOther = stored !== '' && !known;
      const opts = ['<option value="">' + esc(defaultLabel) + '</option>'];
      list.forEach(function (opt) {
        opts.push('<option value="' + esc(opt) + '"' + (stored === opt ? ' selected' : '') + '>' + esc(opt) + '</option>');
      });
      if (!allowOther) {
        // Closed enum: a stored off-list value rides as a selected extra option
        // (viewable/correctable), but there is no "Other…" free-text path.
        if (isOther) {
          opts.push('<option value="' + esc(stored) + '" selected>' + esc(stored) + '</option>');
        }
        return '<select data-staff-select="' + field + '">' + opts.join('') + '</select>';
      }
      opts.push('<option value="__other__"' + (isOther ? ' selected' : '') + '>Other…</option>');
      // The text input is always in the DOM (survives the wholesale innerHTML
      // rebuild); visibility is derived — shown when the stored value is off-list,
      // toggled client-side when "Other…" is picked. It carries data-staff so the
      // shared onchange loop posts its value like any other field.
      const otherHidden = isOther ? '' : ' style="display:none"';
      return '<select data-staff-select="' + field + '">' + opts.join('') + '</select>' +
        '<input type="text" data-staff="' + field + '" data-staff-other="' + field + '" value="' + esc(isOther ? stored : '') + '" placeholder="' + esc(defaultLabel) + '"' + otherHidden + ' />';
    }

    // A stored model or effort; null and '' are inherit.
    function hasStaffValue(value) {
      return value != null && String(value) !== '';
    }

    // The effort list for a row: the model's own list where the provider keys
    // efforts by model and the row's model is listed; else the flat list (model
    // inherited, or off-list — the provider's inherit-safe levels).
    function staffEffortCandidates(member) {
      const model = member.model == null ? '' : String(member.model);
      if (model && Object.prototype.hasOwnProperty.call(effortCandidatesByModel, model)) {
        return effortCandidatesByModel[model];
      }
      return effortCandidates;
    }

    // What the active harness does with a requested value, as one short chip on
    // the control that carries it. A dimension left at inherit requests nothing
    // and an exact grade needs no word, so neither renders a chip — a row with no
    // chip is honoured exactly, which the section help says. The approximate and
    // advisory grades are part of the compatibility contract and reach no
    // subagent row today (adapters grade only the main slot advisory, and main
    // rows carry no controls); they are rendered so the map is total.
    function compatibilityChip(member, field) {
      if (!hasStaffValue(member[field])) { return ''; }
      const entry = modelEffortResolution && modelEffortResolution[member.uid];
      // The base default (providers/base.py) emits entries carrying only the
      // two dimensions — no slot, no roles — so nothing here may key off
      // anything but the dimension.
      const graded = entry && typeof entry === 'object' ? entry[field] : null;
      const status = graded && typeof graded === 'object' ? String(graded.status || '') : '';
      const harness = providerLabel || listProvider || 'this harness';
      let text = '';
      if (status === 'approximate') { text = 'close match, not exact'; }
      else if (status === 'advisory_only') { text = 'advisory — written down, not enforced'; }
      else if (status === 'unsupported') { text = 'no such setting in ' + harness; }
      else if (status === 'invalid') { text = harness + ' cannot read this value'; }
      if (!text) { return ''; }
      return ' <span class="pill muted" data-compat="' + esc(field) + '">' + esc(text) + '</span>';
    }

    function staffRowHtml(member) {
      const roles = (member.roles || []).join(', ');
      const disabled = member.enabled === false ? ' <span class="muted">(disabled)</span>' : '';
      // The main slot (assistant/orchestrator) runs in the user's harness, whose
      // model/effort OpenPhysics neither controls nor influences — so don't offer
      // editors there (a false impression of control). Subagents are dispatched by
      // the orchestrator, so their model/effort is meaningful.
      const isMain = member.slot === 'main';
      // An empty effort list means the provider's renderer does not consume
      // effort (OpenCode), so the row carries no effort control — unless a value
      // is stored, which stays visible so it can be seen and cleared.
      const efforts = staffEffortCandidates(member);
      const effortControl = efforts.length || hasStaffValue(member.effort)
        ? ' <span class="muted">effort</span> ' +
          staffDimControl('effort', member.effort, efforts, 'inherit', false) +
          compatibilityChip(member, 'effort')
        : '';
      const controls = isMain
        ? '<span class="muted">model and effort for main agents must be set manually in your provider.</span>'
        : '<span class="muted">model</span> ' +
          staffDimControl('model', member.model, modelCandidates, 'inherit', true) +
          compatibilityChip(member, 'model') +
          effortControl;
      return '<div class="row" data-uid="' + esc(member.uid) + '">' +
        '<div class="label">' + esc(member.slot || 'member') + ' <span class="muted">· ' + esc(roles) + '</span>' + disabled + '</div>' +
        '<div class="control">' + controls + '</div>' +
      '</div>';
    }

    function pathOf(el) {
      const row = el.closest('[data-path]');
      return row ? row.getAttribute('data-path') : null;
    }

    function postPatch(path, value, scope) {
      const message = { type: 'patch', path, value, scope };
      if (path === 'provider') {
        const requestId = pageId + ':' + (++requestSequence);
        providerSwitch = { requestId, answered: false };
        message.requestId = requestId;
        updateStaffingControls();
      }
      vscode.postMessage(message);
    }

    function bindRows() {
      document.querySelectorAll('[data-expand]').forEach(function (button) {
        button.onclick = function () { const path = pathOf(button); expanded[path] = !expanded[path]; render(); };
      });
      document.querySelectorAll('[data-reset]').forEach(function (button) {
        button.onclick = function () { vscode.postMessage({ type: 'reset', path: pathOf(button), scope: 'project' }); };
      });
      document.querySelectorAll('[data-clear]').forEach(function (button) {
        button.onclick = function () { vscode.postMessage({ type: 'reset', path: pathOf(button), scope: button.getAttribute('data-clear') }); };
      });
      document.querySelectorAll('[data-field]').forEach(function (control) {
        control.onchange = function () {
          const path = control.getAttribute('data-field');
          const field = fieldByPath(path);
          if (!field) { return; }
          const value = readValue(control, field);
          if (value === undefined) { return; }
          postPatch(path, value, 'project');
        };
      });
      document.querySelectorAll('[data-assistant-orchestrator]').forEach(function (control) {
        control.onchange = function () {
          const value = control.value;
          if (value !== 'split' && value !== 'joint') { return; }
          // A custom main carries non-AO roles; the flip strips them to subagents.
          // Hand the host the affected roles so it can confirm before applying;
          // an empty list (custom only in AO distribution) applies directly.
          const demote = assistantOrchestratorDemotions();
          vscode.postMessage({ type: 'assistant-orchestrator', value: value, confirmDemote: demote });
        };
      });
      document.querySelectorAll('[data-layer]').forEach(function (control) {
        control.onchange = function () {
          const path = control.getAttribute('data-lpath');
          const field = fieldByPath(path);
          if (!field) { return; }
          const value = readValue(control, field);
          if (value === undefined) { return; }
          postPatch(path, value, control.getAttribute('data-layer'));
        };
      });
      // String-list editors: edit / remove / add, each mutation reposting the
      // whole (non-empty, trimmed) array through the project patch path. A newly
      // added input is bound in place so it persists on blur without a re-render;
      // empties are dropped, so a blank entry never reaches the config array.
      document.querySelectorAll('.string-list').forEach(function (row) {
        const path = row.getAttribute('data-path');
        function persist() {
          const values = [];
          row.querySelectorAll('[data-sl-item]').forEach(function (input) {
            const v = input.value.trim();
            if (v !== '') { values.push(v); }
          });
          vscode.postMessage({ type: 'patch', path: path, value: values, scope: 'project' });
        }
        function bindItem(input, removeBtn) {
          input.onchange = persist;
          removeBtn.onclick = function () { removeBtn.closest('.sl-item').remove(); persist(); };
        }
        row.querySelectorAll('.sl-item').forEach(function (item) {
          bindItem(item.querySelector('[data-sl-item]'), item.querySelector('[data-sl-remove]'));
        });
        const addBtn = row.querySelector('[data-sl-add]');
        if (addBtn) {
          addBtn.onclick = function () {
            const wrap = document.createElement('div');
            wrap.className = 'sl-item';
            wrap.innerHTML = '<input type="text" class="sl-input" data-sl-item value="" />' +
              '<button class="iconbtn" data-sl-remove title="Remove this entry">✕</button>';
            row.querySelector('.sl-items').appendChild(wrap);
            bindItem(wrap.querySelector('[data-sl-item]'), wrap.querySelector('[data-sl-remove]'));
            wrap.querySelector('[data-sl-item]').focus();
          };
        }
      });
    }

    document.getElementById('search').addEventListener('input', function (event) {
      settingTarget = null;
      query = event.target.value.trim();
      pendingReadinessCheck = null;
      render();
    });

    vscode.postMessage({ type: 'ready' });
  </script>
</body>
</html>`;
}
