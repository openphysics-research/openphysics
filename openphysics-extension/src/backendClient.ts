import type { LayoutRuntimeConfig } from "./layoutRuntime";
import type { DaemonConnection, FlagClearReceipt, RecordedEngineIdentity } from "./types";
import {
  AttentionResponse,
  BlameResponse,
  BuildPolicy,
  CapabilityReport,
  ChangesResponse,
  ClusterGraphsResponse,
  DispatchBlessingResponse,
  GraphResponse,
  HealthResponse,
  InitializeResponse,
  InitProgress,
  ImportProgress,
  MaterialRemoveOutcome,
  LiteratureImportOutcome,
  LiteratureRegisterOutcome,
  LiteratureStatePayload,
  NodeDeleteInventory,
  NodeDeleteResult,
  NodeDetailResponse,
  NodeFlagSummary,
  NodeEditProposal,
  OnboardItem,
  OpenBindingsResponse,
  ProposalEnvelope,
  ProjectGuidanceResponse,
  ProjectGuidanceSave,
  ProviderCapabilitiesResponse,
  ReadinessResponse,
  ReapBindingResponse,
  SessionSummary,
  ShareLinkPrefetchResult,
  SharingApplyResponse,
  SharingAudience,
  SharingCheckpointResponse,
  SharingCheckpointsResponse,
  SharingDetachResponse,
  SharingDiscardResponse,
  SharingDiffResponse,
  SharingDraft,
  SharingNoteFields,
  SharingNoteResponse,
  SharingOrigin,
  SharingOriginWriteResponse,
  SharingPreviewResponse,
  SharingPreviewChoiceResponse,
  SharingProgress,
  SharingPushPreviewResponse,
  SharingPushResponse,
  SharingRestoreResponse,
  SharingScopeKey,
  SharingScopeResponse,
  SharingTrust,
  SharingUnitResponse,
  SharingWorkspaceUnitResponse,
  SharingContents,
  SharingPushAttempt,
  SkillArtifactPreview,
  SkillArtifactDiff,
  SkillDiagnostics,
  SkillBlockReference,
  SkillManifest,
  SkillAuthoringCatalog,
  SkillSourceBlockDetail,
  SkillSourceTree,
  SkillSubstitution,
  SkillStateSubscriptionDoc,
  StaffConfig,
  StaffInductionPreview,
  TargetDeleteResponse,
  TargetEnvelope,
  TargetRow,
  TranscriptImportOutcome,
  WizardCommitResponse,
  WizardDraft,
  WizardStatePayload,
  WizardValidationResponse
} from "./types";
import type { NativeLayoutSnapshot } from "./webview/graph/nativeTypes";
import { createHash } from "node:crypto";

export class BackendHttpError extends Error {
  constructor(
    public readonly status: number,
    public readonly detail: unknown,
    message?: string
  ) {
    super(message ?? `OpenPhysics engine returned HTTP ${status}`);
    this.name = "BackendHttpError";
  }
}

export class HealthConnectionError extends Error {}

export interface BackendClientOptions {
  timeoutMs?: number;
  fetchImpl?: typeof fetch;
  token?: string;
  recordedEngine?: RecordedEngineIdentity;
  identifiesProject?: (health: HealthResponse, url: string) => boolean;
  /** Redirect policy for every daemon request, including SSE reconnects. */
  redirect?: RequestRedirect;
  /** Re-read and identity-check daemon.json after a protected route returns
   *  401. The daemon rotates its token on every restart. */
  refreshConnection?: () => Promise<Pick<DaemonConnection, "baseUrl" | "token" | "recordedEngine">>;
  onCredentialRefresh?: (client: BackendClient) => void;
}

/** What `POST /settings/provider` answers: the config, and, where the call
 *  switched the provider, what the incoming provider's setup did — the result
 *  of each action that completed, and the failure's message where one raised. */
export type ProviderSwitchAnswer = Record<string, unknown> & {
  provider_setup?: { results: unknown[]; error: string | null };
};

export interface ReadinessRequestOptions {
  /** Force one backend host-snapshot/report epoch before serving readiness. */
  revalidate?: boolean;
}

interface RequestOptions {
  refreshCredentials?: boolean;
  timeoutMs?: number;
  headers?: Record<string, string>;
}

// Per-request override for endpoints that run a full compose pass before
// responding (project init, Step 2 commit). On a cold daemon these exceed the
// 5s default transport timeout — uvicorn boot + lifespan compose dominate —
// even though the daemon goes on to finish and persist the payload.
const LONG_REQUEST_TIMEOUT_MS = 60_000;
// Backstop for a wizard-driven `POST /project/initialize`. Its duration scales
// with the machine and the payload — capability probing, provider compose, and
// copying the onboarded material at destination-disk speed — so the wizard does
// not bound it with a short fixed deadline. What this number buys is that a
// wedged engine cannot hold the panel forever; liveness while the call runs is
// `GET /project/initialize/progress`'s job, not this deadline's.
export const INIT_REQUEST_BACKSTOP_TIMEOUT_MS = 600_000;
// The progress read is a lock-free snapshot the daemon answers immediately,
// polled about once a second: a poll that has not answered in five seconds is
// one to skip, not one to keep waiting on.
const INIT_PROGRESS_TIMEOUT_MS = 5_000;
// Readiness and capability reports may synchronously inspect every configured
// host tool. Cold reports have been observed taking roughly four minutes, so
// they must not inherit the generic 5s transport deadline.
const HOST_REPORT_TIMEOUT_MS = 5 * 60_000;
// Every sharing route reads an origin folder, which a sync service may hold
// online-only, and the operations materialize checkpoints. The headless CLI
// gives the same family 600 s.
const SHARING_TIMEOUT_MS = 600_000;

export class BackendClient {
  private baseUrl: string;
  private readonly timeoutMs: number;
  private readonly fetchImpl: typeof fetch;
  private readonly redirect: RequestRedirect;
  private token?: string;
  private engineRecord?: RecordedEngineIdentity;
  private readonly identifiesProject?: BackendClientOptions["identifiesProject"];
  private readonly refreshConnection?: BackendClientOptions["refreshConnection"];
  private readonly onCredentialRefresh?: BackendClientOptions["onCredentialRefresh"];
  private refreshInFlight?: Promise<void>;

  /** The daemon base URL this client targets (e.g. `http://127.0.0.1:54321`). */
  get url(): string {
    return this.baseUrl;
  }

  get recordedEngine(): RecordedEngineIdentity | undefined {
    return this.engineRecord;
  }

  /**
   * Opaque identity of the connection currently used for daemon requests.
   *
   * It deliberately hashes the bearer token rather than exposing it: callers
   * can discard work started against a prior daemon incarnation without ever
   * receiving credential material. The URL and token are serialized with a
   * NUL separator so otherwise ambiguous pairs cannot share an identity.
   */
  get connectionGeneration(): string {
    return createHash("sha256")
      .update(`${this.baseUrl}\u0000${this.token ?? ""}`, "utf8")
      .digest("hex");
  }

  constructor(baseUrl: string, options: BackendClientOptions = {}) {
    this.baseUrl = normalizeBaseUrl(baseUrl);
    this.timeoutMs = options.timeoutMs ?? 5000;
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.redirect = options.redirect ?? "follow";
    this.token = options.token;
    this.engineRecord = options.recordedEngine;
    this.identifiesProject = options.identifiesProject;
    this.refreshConnection = options.refreshConnection;
    this.onCredentialRefresh = options.onCredentialRefresh;
  }

  // The daemon requires this bearer token on every route except `/health`
  // (including the SSE `/events` stream). The token is read from the same
  // `daemon.json` / ready line the connection was resolved from.
  private authHeaders(): Record<string, string> {
    return this.token ? { authorization: `Bearer ${this.token}` } : {};
  }

  async health(signal?: AbortSignal): Promise<HealthResponse> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);
    const requestSignal = signal ? AbortSignal.any([signal, controller.signal]) : controller.signal;
    try {
      requestSignal.throwIfAborted();
      const url = this.baseUrl;
      const response = await this.fetchImpl(`${this.baseUrl}/health`, {
        method: "GET", signal: requestSignal, redirect: "manual",
      }).catch(error => {
        throw new HealthConnectionError(error instanceof Error ? error.message : String(error), { cause: error });
      });
      if (response.status !== 200 || !response.body) {
        controller.abort();
        void response.body?.cancel().catch(() => undefined);
        throw new Error(`The engine health request returned HTTP ${response.status} without a usable answer.`);
      }
      const reader = response.body.getReader();
      const chunks: Uint8Array[] = [];
      let size = 0;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        size += value.byteLength;
        if (size > 64 * 1024) {
          controller.abort();
          void reader.cancel().catch(() => undefined);
          throw new Error("The engine health response exceeds 64 KiB.");
        }
        chunks.push(value);
      }
      requestSignal.throwIfAborted();
      let health: HealthResponse | undefined;
      try {
        health = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(Buffer.concat(chunks)));
      } catch {
        // A parse error can quote the listener's body. Report the missing identity.
      }
      if (typeof health?.fingerprint_salt !== "string" || typeof health.project_fingerprint !== "string") {
        throw new Error("The health response is missing the engine's project identity.");
      }
      if (this.identifiesProject && !this.identifiesProject(health, url)) {
        throw new Error("Another project answered the engine health request.");
      }
      return health;
    } finally {
      clearTimeout(timer);
    }
  }

  graph(): Promise<GraphResponse> {
    return this.get<GraphResponse>("/graph");
  }

  /** Node labels for the targets-board pickers (suggested-node dropdown).
   *  `/nodes` is the filtered stable-graph browse; unfiltered it returns every
   *  stable node label-ordered, and the picker needs only the labels. */
  async listNodeLabels(): Promise<string[]> {
    return (await this.listNodeSummaries()).map((row) => row.label);
  }

  listNodeSummaries(): Promise<NodeFlagSummary[]> {
    return this.get<NodeFlagSummary[]>("/nodes");
  }

  /** Labels of currently-flagged nodes, for the targets board's flagged-suggested warning. */
  listFlaggedNodes(): Promise<string[]> {
    return this.get<string[]>("/nodes/flagged");
  }

  node(label: string): Promise<NodeDetailResponse> {
    return this.get<NodeDetailResponse>(`/node/${encodeURIComponent(label)}`);
  }

  nodeContext(label: string): Promise<unknown> {
    return this.get<unknown>(`/node/${encodeURIComponent(label)}/context`);
  }

  search(query: string): Promise<Array<Record<string, unknown>>> {
    return this.get<Array<Record<string, unknown>>>(`/search?q=${encodeURIComponent(query)}`);
  }

  readiness(options: ReadinessRequestOptions = {}): Promise<ReadinessResponse> {
    return this.get<ReadinessResponse>(
      "/readiness",
      {
        timeoutMs: HOST_REPORT_TIMEOUT_MS,
        ...(options.revalidate
          ? { headers: { "Cache-Control": "no-cache" } }
          : {}),
      },
    );
  }

  settings(): Promise<Record<string, unknown>> {
    return this.get<Record<string, unknown>>("/settings");
  }

  clusters(): Promise<ClusterGraphsResponse> {
    return this.get<ClusterGraphsResponse>("/clusters");
  }

  providerCapabilities(): Promise<ProviderCapabilitiesResponse> {
    return this.get<ProviderCapabilitiesResponse>("/provider/capabilities");
  }

  capabilities(): Promise<CapabilityReport[]> {
    return this.get<CapabilityReport[]>("/capabilities", {
      timeoutMs: HOST_REPORT_TIMEOUT_MS,
    });
  }

  skillManifests(limit = 20, projectRoot?: string): Promise<SkillManifest[]> {
    const params = new URLSearchParams();
    params.set("limit", String(limit));
    if (projectRoot) {
      params.set("project_root", projectRoot);
    }
    return this.get<SkillManifest[]>(`/skills/manifests?${params.toString()}`);
  }

  skillSourceBlocks(projectRoot?: string): Promise<SkillSourceTree> {
    const suffix = projectRoot
      ? `?project_root=${encodeURIComponent(projectRoot)}`
      : "";
    return this.get<SkillSourceTree>(`/skills/source-blocks${suffix}`);
  }

  skillSourceBlock(blockId: string, projectRoot?: string): Promise<SkillSourceBlockDetail> {
    const suffix = projectRoot
      ? `?project_root=${encodeURIComponent(projectRoot)}`
      : "";
    return this.get<SkillSourceBlockDetail>(`/skills/source-block/${encodeURIComponent(blockId)}${suffix}`);
  }

  skillStateSubscriptions(projectRoot?: string): Promise<SkillStateSubscriptionDoc[]> {
    const suffix = projectRoot
      ? `?project_root=${encodeURIComponent(projectRoot)}`
      : "";
    return this.get<SkillStateSubscriptionDoc[]>(`/skills/state-subscriptions${suffix}`);
  }

  skillSubstitutions(): Promise<SkillSubstitution[]> {
    return this.get<SkillSubstitution[]>("/skills/substitutions");
  }

  skillAuthoringCatalog(projectRoot?: string): Promise<SkillAuthoringCatalog> {
    const suffix = projectRoot
      ? `?project_root=${encodeURIComponent(projectRoot)}`
      : "";
    return this.get<SkillAuthoringCatalog>(`/skills/authoring/catalog${suffix}`);
  }

  skillBlockReferences(fragmentId: string, projectRoot?: string): Promise<SkillBlockReference[]> {
    const suffix = projectRoot
      ? `?project_root=${encodeURIComponent(projectRoot)}`
      : "";
    return this.get<SkillBlockReference[]>(
      `/skills/references/${encodeURIComponent(fragmentId)}${suffix}`,
    );
  }

  /** `includeFixtureMatrix` asks the daemon for the staffing-fixture
   *  compositions too — five more compositions on top of the project's own, so
   *  only the workshop's fixture-matrix section sets it. */
  skillDiagnostics(
    projectRoot?: string,
    options: { includeFixtureMatrix?: boolean } = {},
  ): Promise<SkillDiagnostics> {
    const params: string[] = [];
    if (projectRoot) {
      params.push(`project_root=${encodeURIComponent(projectRoot)}`);
    }
    if (options.includeFixtureMatrix) {
      params.push("include_fixture_matrix=true");
    }
    const suffix = params.length ? `?${params.join("&")}` : "";
    return this.request<SkillDiagnostics>(
      "GET",
      `/skills/diagnostics${suffix}`,
      undefined,
      { timeoutMs: LONG_REQUEST_TIMEOUT_MS },
    );
  }

  skillArtifactPreview(
    manifestId?: string,
    targetId?: string,
    projectRoot?: string,
  ): Promise<SkillArtifactPreview> {
    const params = new URLSearchParams();
    if (manifestId) {
      params.set("manifest_id", manifestId);
    }
    if (targetId) {
      params.set("target_id", targetId);
    }
    if (projectRoot) {
      params.set("project_root", projectRoot);
    }
    const suffix = params.toString() ? `?${params.toString()}` : "";
    return this.get<SkillArtifactPreview>(`/skills/artifact-preview${suffix}`);
  }

  skillArtifactDiff(targetId?: string, projectRoot?: string): Promise<SkillArtifactDiff> {
    const params = new URLSearchParams();
    if (targetId) {
      params.set("target_id", targetId);
    }
    if (projectRoot) {
      params.set("project_root", projectRoot);
    }
    const suffix = params.toString() ? `?${params.toString()}` : "";
    return this.get<SkillArtifactDiff>(`/skills/artifact-diff${suffix}`);
  }

  initializeProject(
    payload: WizardDraft & {
      project_root?: string;
      consent?: {
        transcript_reading: boolean;
        auto_whitelist_tools: boolean;
        dont_ask_again: boolean;
      };
      /** Echoed by `GET /project/initialize/progress`, so a poller can tell its
       *  own run from another window's. */
      client_request_id?: string;
    } = {},
    options: { timeoutMs?: number } = {}
  ): Promise<InitializeResponse> {
    // First-ever init on a cold daemon runs uvicorn startup + lifespan
    // compose + project-init compose before the response is written. The
    // default 5s transport timeout aborts that on slower machines, even
    // though the daemon goes on to finish and persist the wizard payload.
    // A caller that renders progress and recovers an unknown outcome passes a
    // longer backstop; callers that only log a failure keep this one.
    return this.post("/project/initialize", payload, {
      timeoutMs: options.timeoutMs ?? LONG_REQUEST_TIMEOUT_MS,
    });
  }

  /** The daemon's snapshot of the initialization it is running, or the
   *  completed run's retained outcome. Polled while `initializeProject` is in
   *  flight, and read afterwards by a caller whose transport gave up. */
  initializeProgress(): Promise<InitProgress> {
    return this.get<InitProgress>("/project/initialize/progress", {
      timeoutMs: INIT_PROGRESS_TIMEOUT_MS,
    });
  }

  prefetchShareLink(url: string): Promise<ShareLinkPrefetchResult> {
    // The daemon fetches the share content inline (single-flight per URL), so
    // the request runs as long as the fetch — same override as init, not the
    // 5s default.
    return this.post<ShareLinkPrefetchResult>(
      "/wizard/share-link/prefetch",
      { url },
      { timeoutMs: LONG_REQUEST_TIMEOUT_MS }
    );
  }

  /** Bootstrap state: `wizard_active`, the material onboarded at init, and —
   *  while the provider is codex — the `codex_hooks` block. Step-2 field values
   *  are not here; they are config leaves, read with the settings. */
  getWizardState(): Promise<WizardStatePayload> {
    return this.get<WizardStatePayload>("/project/wizard-state");
  }

  commitWizardStep2(payload: WizardDraft & { client_request_id?: string }): Promise<WizardCommitResponse> {
    // Finish Setup may have to complete the same first-run stages as init.
    return this.post<WizardCommitResponse>("/project/wizard-step2/commit", payload, {
      timeoutMs: INIT_REQUEST_BACKSTOP_TIMEOUT_MS,
    });
  }

  /** Everything the Literature panel renders, in one read. */
  getLiteratureState(): Promise<LiteratureStatePayload> {
    return this.get<LiteratureStatePayload>("/literature/state");
  }

  setPaperBuildPolicy(
    identifier: string,
    buildPolicy: BuildPolicy
  ): Promise<Record<string, unknown>> {
    return this.post<Record<string, unknown>>("/literature/build-policy", {
      identifier,
      build_policy: buildPolicy,
    });
  }

  setImportedMaterialPolicy(
    kind: "document" | "transcript",
    key: string,
    buildPolicy: BuildPolicy
  ): Promise<Record<string, unknown>> {
    return this.post<Record<string, unknown>>("/literature/material-policy", {
      kind,
      key,
      build_policy: buildPolicy,
    });
  }

  registerPapers(
    papers: Array<{ identifiers: string[]; relevance: string; tier?: number }>
  ): Promise<LiteratureRegisterOutcome> {
    // Registration resolves each identifier against INSPIRE/arXiv inline —
    // network-bound like init, so the long override, not the 5s default.
    return this.post<LiteratureRegisterOutcome>(
      "/literature/register",
      { papers },
      { timeoutMs: LONG_REQUEST_TIMEOUT_MS }
    );
  }

  importLiteratureMaterial(payload: {
    paths?: OnboardItem[];
    share_links?: { url: string; build_policy: BuildPolicy }[];
    /** Echoed by `GET /literature/import/progress`, so the submitting panel
     *  can match the running copy to its own row. */
    client_request_id?: string;
  }): Promise<LiteratureImportOutcome> {
    // A folder copies at destination-disk speed and a share link fetches
    // over the network, so the request is held open on the same backstop as
    // an initialization while the panel renders progress.
    return this.post<LiteratureImportOutcome>("/literature/import", payload, {
      timeoutMs: INIT_REQUEST_BACKSTOP_TIMEOUT_MS,
    });
  }

  /** The daemon's snapshot of the import it is running. Polled while
   *  `importLiteratureMaterial` is in flight. */
  importProgress(): Promise<ImportProgress> {
    return this.get<ImportProgress>("/literature/import/progress", {
      timeoutMs: INIT_PROGRESS_TIMEOUT_MS,
    });
  }

  /** Remove one imported document or transcript: the copy under the import
   *  folder, its manifest row, and its seed target while still untouched. */
  removeImportedMaterial(
    kind: "document" | "transcript",
    key: string
  ): Promise<MaterialRemoveOutcome> {
    return this.post<MaterialRemoveOutcome>("/literature/material-remove", {
      kind,
      key,
    });
  }

  postTargetCreate(payload: Record<string, unknown>): Promise<TargetEnvelope> {
    return this.post<TargetEnvelope>("/target/create", payload);
  }

  postTargetPropose(payload: Record<string, unknown>): Promise<TargetEnvelope> {
    return this.post<TargetEnvelope>("/target/propose", payload);
  }

  postTargetUpdate(
    targetId: string,
    payload: Record<string, unknown>
  ): Promise<TargetEnvelope> {
    return this.post<TargetEnvelope>(
      `/target/${encodeURIComponent(targetId)}/update`,
      payload
    );
  }

  getTarget(targetId: string): Promise<TargetRow> {
    return this.get<TargetRow>(`/target/${encodeURIComponent(targetId)}`);
  }

  setTargetActive(targetId: string, active: boolean): Promise<TargetEnvelope> {
    return this.post<TargetEnvelope>(
      `/target/${encodeURIComponent(targetId)}/active`,
      { active }
    );
  }

  listTargets(params: { state?: string; active?: boolean } = {}): Promise<TargetRow[]> {
    const query = new URLSearchParams();
    if (params.state) {
      query.set("state", params.state);
    }
    if (params.active !== undefined) {
      query.set("active", String(params.active));
    }
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return this.get<TargetRow[]>(`/targets${suffix}`);
  }

  /** Brief/report/relay header rows (comm.search's HTTP shadow). */
  communications(
    params: {
      target_id?: string;
      role_set?: string;
      kind?: string;
      since?: string;
      until?: string;
      substring?: string;
      limit?: number;
    } = {}
  ): Promise<Array<Record<string, unknown>>> {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== null && value !== "") {
        query.set(key, String(value));
      }
    }
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return this.get<Array<Record<string, unknown>>>(`/communications${suffix}`);
  }

  /** One communication row with its full payload. */
  communication(id: string): Promise<Record<string, unknown>> {
    return this.get<Record<string, unknown>>(`/communications/${encodeURIComponent(id)}`);
  }

  /** node_review_judgments rows, newest first. */
  nodeReviewJudgments(label?: string, limit = 100): Promise<Array<Record<string, unknown>>> {
    const query = new URLSearchParams();
    if (label) {
      query.set("label", label);
    }
    query.set("limit", String(limit));
    return this.get<Array<Record<string, unknown>>>(`/judgments?${query.toString()}`);
  }

  transitionTarget(
    targetId: string,
    toState: string,
    reason?: string
  ): Promise<TargetEnvelope> {
    return this.post<TargetEnvelope>(
      `/target/${encodeURIComponent(targetId)}/transition`,
      { to_state: toState, ...(reason !== undefined ? { reason } : {}) }
    );
  }

  /** Accept or reject a staged agent edit (accepting restarts the review loop).
   *  `editToken` names the staged edit the person was shown; null sends none. */
  resolveTargetPendingEdit(
    targetId: string,
    accept: boolean,
    editToken: string | null = null
  ): Promise<TargetEnvelope> {
    return this.post<TargetEnvelope>(
      `/target/${encodeURIComponent(targetId)}/pending-edit`,
      { accept, ...(editToken !== null ? { edit_token: editToken } : {}) }
    );
  }

  /** Complete a `blocked` target directly, at its current revision.
   *  The human's route: an agent commits the same decision through
   *  `target.accept_blocked` only under the effective `workflow.auto_target`,
   *  so the caller must have taken an explicit user confirmation first. */
  acceptBlockedTarget(targetId: string, reason: string): Promise<TargetEnvelope> {
    return this.post<TargetEnvelope>(
      `/target/${encodeURIComponent(targetId)}/accept-blocked`,
      { reason }
    );
  }

  /** Allow one refused dispatch after explicit user confirmation. */
  blessDispatch(targetId: string, refusalId: string): Promise<DispatchBlessingResponse> {
    return this.post<DispatchBlessingResponse>(
      `/target/${encodeURIComponent(targetId)}/bless-dispatch`,
      { refusal_id: refusalId }
    );
  }

  /** Continue a `blocked` or `completed` target on the SAME revision,
   *  recording what the resume answers. Distinct from a plan-changing content
   *  edit, which bumps the revision and supersedes the loop's briefs, reports,
   *  and judgments; resume supersedes nothing, so every linkage survives.
   *  The human's route (an agent's `target.resume` commits it only under the
   *  effective `workflow.auto_target`): the caller must have taken an explicit
   *  user confirmation, and the reason is required. */
  resumeTarget(targetId: string, reason: string): Promise<TargetEnvelope> {
    return this.post<TargetEnvelope>(
      `/target/${encodeURIComponent(targetId)}/resume`,
      { reason }
    );
  }

  /** Mark a target completed from any state — the human's hand-complete. No
   *  completion gate runs, so the caller must have taken an explicit user
   *  confirmation first; this route also acknowledges the confirm-done item.
   *  An agent's `target.complete` has this reach only under the effective
   *  `workflow.auto_target`, and acknowledges nothing. */
  completeTarget(targetId: string, reason?: string): Promise<TargetEnvelope> {
    return this.post<TargetEnvelope>(
      `/target/${encodeURIComponent(targetId)}/complete`,
      reason !== undefined ? { reason } : {}
    );
  }

  /** What a delete of this target would remove — its abandoned prenode husks,
   *  their Stages and the products those Stages recorded — without writing
   *  anything. A held-back target refuses the dry run exactly as it refuses the
   *  delete, so `{ok:false}` here is the refusal to surface instead of a
   *  confirmation. */
  previewTargetDelete(targetId: string): Promise<TargetDeleteResponse> {
    return this.post<TargetDeleteResponse>(
      `/target/${encodeURIComponent(targetId)}/delete`,
      { dry_run: true }
    );
  }

  /** Hard-delete a target, taking its husks and Stages with it. The caller must
   *  have confirmed against `previewTargetDelete`: this is not reversible. */
  deleteTarget(targetId: string): Promise<TargetDeleteResponse> {
    return this.post<TargetDeleteResponse>(
      `/target/${encodeURIComponent(targetId)}/delete`,
      {}
    );
  }

  // ---- Node-edit proposals ----

  /** Every pending node-edit proposal, each carrying the proposed fields and
   *  the subject's live values for exactly those fields. */
  listProposals(): Promise<NodeEditProposal[]> {
    return this.get<NodeEditProposal[]>("/proposals");
  }

  /** Apply a proposal through the human edit path and wipe the pending row.
   *  Refuses a stale subject, so the caller must surface `{ok:false}`. */
  acceptProposal(id: number, clear?: { flag_token?: string | null; reason?: string }): Promise<ProposalEnvelope> {
    return this.post<ProposalEnvelope>(
      `/proposal/${encodeURIComponent(String(id))}/accept`,
      clear ? { clear_flag: true, ...clear } : {}
    );
  }

  /** Discard a proposal, optionally recording why against the audit row. */
  rejectProposal(id: number, reason?: string): Promise<ProposalEnvelope> {
    return this.post<ProposalEnvelope>(
      `/proposal/${encodeURIComponent(String(id))}/reject`,
      reason !== undefined ? { reason } : {}
    );
  }

  // ---- Attention inbox ----

  attention(): Promise<AttentionResponse> {
    return this.get<AttentionResponse>("/attention");
  }

  ackAttentionItem(itemId: string, unack = false): Promise<AttentionResponse> {
    return this.post<AttentionResponse>("/attention/ack", {
      item_id: itemId,
      ...(unack ? { unack: true } : {}),
    });
  }

  // ---- Sharing -----------------------------------------------------------
  //
  // Reads return their payload directly. Every write answers in the `{ok}`
  // family: a domain refusal is `{ok: false, errors}` at HTTP 200, which the
  // caller renders as the route answered it.

  /** The attached origins, by label then id. */
  sharingOrigins(): Promise<SharingOrigin[]> {
    return this.get<SharingOrigin[]>("/sharing/origins", { timeoutMs: SHARING_TIMEOUT_MS });
  }

  /** Every checkpoint file the origin holds, with its arrival state. */
  sharingCheckpoints(originId: string): Promise<SharingCheckpointsResponse> {
    return this.get<SharingCheckpointsResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/checkpoints`,
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** One checkpoint: its listing row and its manifest. */
  sharingCheckpoint(originId: string, checkpointId: string): Promise<SharingCheckpointResponse> {
    return this.get<SharingCheckpointResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/checkpoints/${encodeURIComponent(checkpointId)}`,
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  sharingPreviewChoice(
    originId: string,
    operation: "pull" | "move_base",
    previewId: string,
    choiceId: string
  ): Promise<SharingPreviewChoiceResponse> {
    const query = new URLSearchParams({ preview_id: previewId, choice_id: choiceId });
    return this.sharingPreviewInspection(originId, operation, query);
  }

  sharingPreviewUnit(
    originId: string,
    operation: "pull" | "move_base",
    previewId: string,
    family: string,
    id: string,
    published: boolean,
  ): Promise<SharingPreviewChoiceResponse> {
    const query = new URLSearchParams({ preview_id: previewId, family, id });
    if (published) query.set("published", "true");
    return this.sharingPreviewInspection(originId, operation, query);
  }

  private sharingPreviewInspection(
    originId: string, operation: "pull" | "move_base", query: URLSearchParams,
  ): Promise<SharingPreviewChoiceResponse> {
    if (operation === "pull") {
      return this.get<SharingPreviewChoiceResponse>(
        `/sharing/origins/${encodeURIComponent(originId)}/pull/choice?${query}`,
        { timeoutMs: SHARING_TIMEOUT_MS }
      );
    }
    return this.get<SharingPreviewChoiceResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/move-base/choice?${query}`,
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  sharingContents(originId: string, checkpointId: string): Promise<SharingContents> {
    return this.get(`/sharing/origins/${encodeURIComponent(originId)}/checkpoints/${encodeURIComponent(checkpointId)}/contents`, { timeoutMs: SHARING_TIMEOUT_MS });
  }

  sharingWorkspaceUnit(family: string, unitId: string, member?: string): Promise<SharingWorkspaceUnitResponse> {
    const query = new URLSearchParams({ family, id: unitId });
    if (member !== undefined) query.set("member", member);
    return this.get(`/sharing/workspace/unit?${query}`, { timeoutMs: SHARING_TIMEOUT_MS });
  }

  rebindSharingOrigin(originId: string, folder: string): Promise<SharingOriginWriteResponse> {
    return this.post(`/sharing/origins/${encodeURIComponent(originId)}/rebind`, { folder }, { timeoutMs: SHARING_TIMEOUT_MS });
  }

  sharingPushAttempts(originId: string): Promise<SharingPushAttempt[]> {
    return this.get(`/sharing/origins/${encodeURIComponent(originId)}/push-attempts`, { timeoutMs: SHARING_TIMEOUT_MS });
  }

  /** One unit of a checkpoint, read from its materialization. */
  sharingUnit(
    originId: string,
    checkpointId: string,
    family: string,
    unitId: string,
    member?: string
  ): Promise<SharingUnitResponse> {
    const query = new URLSearchParams({ family, id: unitId });
    if (member !== undefined) { query.set("member", member); }
    return this.get<SharingUnitResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/checkpoints/${encodeURIComponent(checkpointId)}/unit?${query.toString()}`,
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** The origin's draft: its base, selected scope and pending sources. */
  sharingDraft(originId: string): Promise<SharingDraft> {
    return this.get<SharingDraft>(
      `/sharing/origins/${encodeURIComponent(originId)}/draft`,
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** A structured Diff; each side is `workspace` or `<origin_id>:<checkpoint_id>`.
   *  `clientRequestId` rides the progress snapshot of each checkpoint side's
   *  origin while the Diff runs. */
  sharingDiff(left: string, right: string, clientRequestId?: string): Promise<SharingDiffResponse> {
    const query = new URLSearchParams({ left, right });
    if (clientRequestId !== undefined) {
      query.set("client_request_id", clientRequestId);
    }
    return this.get<SharingDiffResponse>(`/sharing/diff?${query.toString()}`, {
      timeoutMs: SHARING_TIMEOUT_MS,
    });
  }

  /** The daemon's snapshot of the operation of an origin it is running,
   *  polled while a request of the panel's own is in flight. A lock-free read
   *  the daemon answers at once, so it takes the progress polls' timeout. */
  sharingProgress(originId: string): Promise<SharingProgress> {
    return this.get<SharingProgress>(
      `/sharing/origins/${encodeURIComponent(originId)}/progress`,
      { timeoutMs: INIT_PROGRESS_TIMEOUT_MS }
    );
  }

  /** Create an origin in an absolute folder and attach it. */
  createSharingOrigin(payload: {
    folder: string;
    label: string;
    audience: SharingAudience;
  }): Promise<SharingOriginWriteResponse> {
    return this.post<SharingOriginWriteResponse>("/sharing/origins/create", payload, {
      timeoutMs: SHARING_TIMEOUT_MS,
    });
  }

  /** Attach the origin a folder holds, or bind the folder to an origin already
   *  attached. */
  attachSharingOrigin(folder: string): Promise<SharingOriginWriteResponse> {
    return this.post<SharingOriginWriteResponse>(
      "/sharing/origins/attach",
      { folder },
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** Drop an origin with its draft and every Push attempt. The caller must have
   *  confirmed first; the answer's `warnings` name each checkpoint published
   *  but no longer recorded. */
  detachSharingOrigin(originId: string): Promise<SharingDetachResponse> {
    return this.post<SharingDetachResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/detach`,
      undefined,
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** Select the scope keys the origin's next Push carries. */
  selectSharingScope(originId: string, scope: SharingScopeKey[]): Promise<SharingScopeResponse> {
    return this.post<SharingScopeResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/scope`,
      { scope },
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** Edit a checkpoint's note under the editor's collaborator name: each field
   *  given is set, an empty string clearing it, and one not given is left. */
  setSharingNote(
    originId: string,
    checkpointId: string,
    collaboratorName: string,
    fields: SharingNoteFields
  ): Promise<SharingNoteResponse> {
    return this.post<SharingNoteResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/checkpoints/${encodeURIComponent(checkpointId)}/note`,
      { collaborator_name: collaboratorName, ...noteBody(fields) },
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** Prepare a Pull of one checkpoint; `revisit` reopens the dispositions
   *  recorded for it, and `trust` names the trust policy the preview is
   *  prepared under. An ordinary repeat answers the no-op. */
  previewSharingPull(
    originId: string,
    checkpoint: string,
    revisit = false,
    trust: SharingTrust = {},
    clientRequestId?: string
  ): Promise<SharingPreviewResponse> {
    return this.post<SharingPreviewResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/pull/preview`,
      {
        checkpoint,
        ...(revisit ? { revisit: true } : {}),
        ...trustBody(trust),
        ...requestIdBody(clientRequestId),
      },
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** Recompute a held plan without installing it. The answers replace the
   * current explicit answers; the response holds a fresh preview id. */
  resolveSharingPreview(
    originId: string,
    operation: "pull" | "move_base",
    previewId: string,
    choices: Record<string, string>,
    clientRequestId?: string
  ): Promise<SharingPreviewResponse> {
    const body = { preview_id: previewId, choices, ...requestIdBody(clientRequestId) };
    if (operation === "pull") {
      return this.post<SharingPreviewResponse>(
        `/sharing/origins/${encodeURIComponent(originId)}/pull/resolve`,
        body,
        { timeoutMs: SHARING_TIMEOUT_MS }
      );
    }
    return this.post<SharingPreviewResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/move-base/resolve`,
      body,
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** Drop a held preview the panel set aside, releasing what the daemon holds
   *  for it. */
  discardSharingPreview(
    originId: string,
    operation: "pull" | "move_base",
    previewId: string
  ): Promise<SharingDiscardResponse> {
    const body = { preview_id: previewId };
    if (operation === "pull") {
      return this.post<SharingDiscardResponse>(
        `/sharing/origins/${encodeURIComponent(originId)}/pull/discard`,
        body,
        { timeoutMs: SHARING_TIMEOUT_MS }
      );
    }
    return this.post<SharingDiscardResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/move-base/discard`,
      body,
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** Apply a held Pull preview with the answers keyed by its choice ids;
   *  `loadModified` is the user's answer, for this request alone, to loading a
   *  checkpoint whose database was changed outside OpenPhysics. */
  applySharingPull(
    originId: string,
    previewId: string,
    choices: Record<string, string>,
    clientRequestId?: string,
    loadModified = false
  ): Promise<SharingApplyResponse> {
    return this.post<SharingApplyResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/pull`,
      {
        preview_id: previewId,
        choices,
        ...loadModifiedBody(loadModified),
        ...requestIdBody(clientRequestId),
      },
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** Prepare a Move Base onto one checkpoint, under the trust policy `trust`
   *  names. */
  previewSharingMoveBase(
    originId: string,
    checkpoint: string,
    trust: SharingTrust = {},
    clientRequestId?: string
  ): Promise<SharingPreviewResponse> {
    return this.post<SharingPreviewResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/move-base/preview`,
      { checkpoint, ...trustBody(trust), ...requestIdBody(clientRequestId) },
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** Apply a held Move Base preview with the answers keyed by its choice ids;
   *  `loadModified` as for a Pull. */
  applySharingMoveBase(
    originId: string,
    previewId: string,
    choices: Record<string, string>,
    clientRequestId?: string,
    loadModified = false
  ): Promise<SharingApplyResponse> {
    return this.post<SharingApplyResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/move-base`,
      {
        preview_id: previewId,
        choices,
        ...loadModifiedBody(loadModified),
        ...requestIdBody(clientRequestId),
      },
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** Capture the workspace and record the Push that would publish it. A given
   *  `scope` is selected as the draft's scope first; a given label and message
   *  become the checkpoint's note once the Push publishes it. */
  previewSharingPush(
    originId: string,
    collaboratorName: string,
    scope?: SharingScopeKey[],
    note: SharingNoteFields = {},
    clientRequestId?: string
  ): Promise<SharingPushPreviewResponse> {
    return this.post<SharingPushPreviewResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/push/preview`,
      {
        collaborator_name: collaboratorName,
        ...(scope === undefined ? {} : { scope }),
        ...noteBody(note),
        ...requestIdBody(clientRequestId),
      },
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** Confirm a previewed Push attempt and publish it into the origin folder, or
   *  retry one an unreachable folder left unverified. The caller must have
   *  confirmed against the Push preview. */
  confirmSharingPush(
    originId: string,
    attemptId: string,
    clientRequestId?: string
  ): Promise<SharingPushResponse> {
    return this.post<SharingPushResponse>(
      `/sharing/origins/${encodeURIComponent(originId)}/push`,
      { attempt_id: attemptId, ...requestIdBody(clientRequestId) },
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  /** Restore this fresh workspace from a checkpoint of the origin a folder
   *  holds; `loadModified` as for a Pull. */
  restoreSharingWorkspace(
    folder: string,
    checkpoint: string,
    clientRequestId?: string,
    loadModified = false
  ): Promise<SharingRestoreResponse> {
    return this.post<SharingRestoreResponse>(
      "/sharing/restore-workspace",
      {
        folder,
        checkpoint,
        ...loadModifiedBody(loadModified),
        ...requestIdBody(clientRequestId),
      },
      { timeoutMs: SHARING_TIMEOUT_MS }
    );
  }

  // ---- Filtered change-log read for the activity pulse + audit view ----

  changes(
    params: {
      limit?: number;
      operations?: string[];
      targetKinds?: string[];
      actors?: string[];
      since?: string;
      until?: string;
      groupBy?: "target" | "session" | "time";
      collapseCascades?: boolean;
    } = {}
  ): Promise<ChangesResponse> {
    const query = new URLSearchParams();
    if (params.limit !== undefined) {
      query.set("limit", String(params.limit));
    }
    // A comma-joined list filters server-side (filter-then-limit), so rare
    // event types survive the recent-window truncation. An *empty* array is a
    // deliberate "match nothing" and is still sent (as ""); `undefined` omits.
    if (params.operations !== undefined) {
      query.set("operations", params.operations.join(","));
    }
    if (params.targetKinds !== undefined) {
      query.set("target_kinds", params.targetKinds.join(","));
    }
    if (params.actors !== undefined) {
      query.set("actors", params.actors.join(","));
    }
    if (params.since) {
      query.set("since", params.since);
    }
    if (params.until) {
      query.set("until", params.until);
    }
    if (params.groupBy) {
      query.set("group_by", params.groupBy);
    }
    if (params.collapseCascades) {
      query.set("collapse_cascades", "true");
    }
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return this.get<ChangesResponse>(`/changes${suffix}`);
  }

  updateWorkflowSettings(settings: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.post<Record<string, unknown>>("/settings/workflow", settings);
  }

  updateWorkflowFeatureSettings(settings: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.post<Record<string, unknown>>("/settings/workflow-features", settings);
  }

  runProviderSetupAction(actionId: string): Promise<unknown> {
    // A configure action retires the previous harness's artifacts before it
    // writes, so it takes the long deadline, as a switch does.
    return this.post<unknown>(
      "/provider/setup-action",
      { action_id: actionId },
      { timeoutMs: LONG_REQUEST_TIMEOUT_MS }
    );
  }

  updateProvider(provider: string): Promise<ProviderSwitchAnswer> {
    // A switch retires, configures, restores the staffing and composes before
    // it answers — the same long-running shape as the wizard's commit.
    return this.post<ProviderSwitchAnswer>(
      "/settings/provider",
      { provider },
      { timeoutMs: LONG_REQUEST_TIMEOUT_MS }
    );
  }

  /** Apply a provider staffing preset to the roster as one member patch. */
  applyStaffPreset(preset: string): Promise<Record<string, unknown>> {
    return this.post<Record<string, unknown>>("/settings/staff/preset", { preset });
  }

  previewStaffInduction(staff: StaffConfig): Promise<StaffInductionPreview> {
    return this.post<StaffInductionPreview>("/settings/staff/preview-induction", { staff });
  }

  /**
   * Rewrite the main staff between the split and joint Assistant/Orchestrator
   * shapes. The daemon owns the translation (it rebuilds the main slot,
   * preserving subagents and demoting any non-AO role on a main to its own
   * subagent); the caller sends only the choice, never a staff array.
   */
  setAssistantOrchestrator(value: "split" | "joint"): Promise<Record<string, unknown>> {
    return this.post<Record<string, unknown>>("/settings/assistant-orchestrator", { value });
  }

  getSettingsResolved(): Promise<Record<string, unknown>> {
    return this.get<Record<string, unknown>>("/settings/resolved");
  }

  /** The staged agent config patch awaiting the user, or null. */
  getPendingConfigEdit(): Promise<{ pending_edit: Record<string, unknown> | null }> {
    return this.get<{ pending_edit: Record<string, unknown> | null }>("/settings/pending-edit");
  }

  /** Apply or discard the staged settings named by `paths`. `editToken`
   *  identifies the whole edit the person was shown. */
  resolvePendingConfigEdit(
    accept: boolean,
    editToken: string | null,
    paths: readonly string[]
  ): Promise<Record<string, unknown>> {
    return this.post<Record<string, unknown>>("/settings/pending-edit", {
      accept,
      ...(editToken !== null ? { edit_token: editToken } : {}),
      paths,
    });
  }

  patchSetting(path: string, value: unknown, scope: "user" | "project" = "project"): Promise<Record<string, unknown>> {
    return this.post<Record<string, unknown>>("/settings/patch", { path, value, scope });
  }

  resetSetting(path: string, scope: "user" | "project" = "project"): Promise<Record<string, unknown>> {
    return this.post<Record<string, unknown>>("/settings/reset", { path, scope });
  }

  /** UI-level executability gate for a picked binary / routing command (Settings). */
  validateExecutable(path: string): Promise<{ ok: boolean; path: string; reason: string | null }> {
    return this.post<{ ok: boolean; path: string; reason: string | null }>(
      "/capabilities/validate-executable",
      { path }
    );
  }

  // Fire-and-notify: ok means the install *started* (or a pre-flight error);
  // completion arrives via settings_changed SSE + the children report's
  // install_state, not this response.
  installCapability(
    capabilityId: string
  ): Promise<{ ok: boolean; started?: boolean; message: string }> {
    return this.post<{ ok: boolean; started?: boolean; message: string }>(
      "/capabilities/install",
      { capability_id: capabilityId }
    );
  }

  /**
   * Rebuild the project's Python environment on its intended base build,
   * keeping the packages installed into it. Fire-and-notify like Install:
   * `ok` means "started". Its own route, never a branch of Install — Install's
   * early return for an environment that resolves is what protects that
   * environment's packages.
   */
  rebuildProjectEnvironment(): Promise<{ ok: boolean; started?: boolean; message: string }> {
    return this.post<{ ok: boolean; started?: boolean; message: string }>(
      "/capabilities/rebuild-environment",
      {}
    );
  }

  updateFlagRepairMode(enabled: boolean): Promise<Record<string, unknown>> {
    return this.post<Record<string, unknown>>("/settings/flag-repair-mode", { enabled });
  }

  updateAgentFlagClearing(enabled: boolean): Promise<Record<string, unknown>> {
    return this.post<Record<string, unknown>>("/settings/agent-flag-clearing", { enabled });
  }

  updateLabelsLocked(enabled: boolean): Promise<Record<string, unknown>> {
    return this.post<Record<string, unknown>>("/settings/labels-locked", { enabled });
  }

  /** Ask the daemon to shut down gracefully (`POST /admin/shutdown`). */
  shutdownDaemon(): Promise<{ ok: boolean }> {
    return this.post<{ ok: boolean }>("/admin/shutdown", undefined, { refreshCredentials: false });
  }

  composeSkills(projectRoot?: string): Promise<Record<string, unknown>> {
    const body = projectRoot ? { project_root: projectRoot } : undefined;
    return this.post<Record<string, unknown>>("/skills/compose", body);
  }

  scaffoldRole(id: string): Promise<{ path: string; id: string }> {
    return this.post<{ path: string; id: string }>("/skills/authoring/scaffold/role", { id });
  }

  scaffoldCapability(id: string): Promise<{ path: string; id: string }> {
    return this.post<{ path: string; id: string }>(
      "/skills/authoring/scaffold/capability",
      { id },
    );
  }

  authoringPredicates(): Promise<{
    state: string[];
    staffing_attributes: string[];
    brief: string[];
    startup_brief_has: boolean;
  }> {
    return this.get("/skills/authoring/predicates");
  }

  authoringPreview(
    role: string,
    options: {
      stateOverrides?: Record<string, unknown>;
      staffOverrides?: Record<string, unknown>;
      capabilities?: Record<string, unknown>;
    } = {},
  ): Promise<{
    ok: boolean;
    bundles: Array<{ bundle_id: string; bundle_kind: string; role_id: string | null; title: string; body: string }>;
    diagnostics: Array<Record<string, unknown>>;
  }> {
    return this.post("/skills/authoring/preview", {
      role,
      state_overrides: options.stateOverrides ?? {},
      staff_overrides: options.staffOverrides ?? {},
      capabilities: options.capabilities ?? {},
    });
  }

  authoringRoles(): Promise<Array<{
    role_id: string;
    display_name: string;
    display_order: number;
    must_be_main: boolean;
    can_orchestrate: boolean;
  }>> {
    return this.get("/skills/authoring/roles");
  }

  authoringCapabilities(): Promise<Array<{
    capability_id: string;
    display_name: string;
    render_as_separate_skill_file: boolean;
    render_when_unattached: boolean;
  }>> {
    return this.get("/skills/authoring/capabilities");
  }

  authoringValidate(): Promise<{ diagnostics: Array<Record<string, unknown>> }> {
    return this.post<{ diagnostics: Array<Record<string, unknown>> }>(
      "/skills/authoring/validate",
    );
  }

  authoringStatus(): Promise<{
    authoring_mode: boolean;
    marker_path: string;
    marker_exists: boolean;
    library_revision: string | null;
  }> {
    return this.get("/skills/authoring/status");
  }

  projectGuidance(): Promise<ProjectGuidanceResponse> {
    return this.get<ProjectGuidanceResponse>("/project-guidance");
  }

  updateProjectGuidance(body: ProjectGuidanceSave): Promise<ProjectGuidanceResponse> {
    return this.post<ProjectGuidanceResponse>("/project-guidance", body);
  }

  workflowStatus(params: { scope?: string } = {}): Promise<Record<string, unknown>> {
    const query = new URLSearchParams();
    if (params.scope) {
      query.set("scope", params.scope);
    }
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return this.get<Record<string, unknown>>(`/workflow-status${suffix}`);
  }

  workPlan(includeContent = true): Promise<Record<string, unknown>> {
    return this.get<Record<string, unknown>>(`/work-plan?include_content=${encodeURIComponent(String(includeContent))}`);
  }

  saveLayout(positions: Array<{ label: string; x: number; y: number }>): Promise<unknown> {
    return this.post<unknown>("/layout", { positions });
  }

  /** Read the daemon-owned native graph layout snapshot. This is a cached
   * read: activation and retry are separate calls so a panel refresh cannot
   * accidentally relaunch the coordinator. */
  getNativeLayout(): Promise<NativeLayoutSnapshot> {
    return this.get<NativeLayoutSnapshot>("/graph/layout");
  }

  /** Supply the local extension host's Node runtime without starting a solve. */
  configureLayoutRuntime(config: LayoutRuntimeConfig & { retry_native?: boolean }): Promise<Record<string, unknown>> {
    return this.post<Record<string, unknown>>("/graph/layout/runtime", config);
  }

  /** Renew this panel's coordinator lease. The daemon decides whether a
   * launch or invalidation is needed; callers only maintain interest. */
  activateNativeLayout(clientId: string): Promise<NativeLayoutSnapshot> {
    return this.post<NativeLayoutSnapshot>("/graph/layout/activate", { client_id: clientId });
  }

  /** Release this panel's coordinator lease. */
  deactivateNativeLayout(clientId: string): Promise<{ ok: boolean }> {
    return this.post<{ ok: boolean }>("/graph/layout/deactivate", { client_id: clientId });
  }

  /** Explicitly retry a failed native solve. */
  retryNativeLayout(clientId: string): Promise<NativeLayoutSnapshot> {
    return this.post<NativeLayoutSnapshot>("/graph/layout/retry", { client_id: clientId });
  }

  /** Explicitly arrange the graph afresh through the layout coordinator. */
  recomputeNativeLayout(clientId: string): Promise<NativeLayoutSnapshot> {
    return this.post<NativeLayoutSnapshot>("/graph/layout/recompute", { client_id: clientId });
  }

  /** The graph viewer's fold blob (opaque here; the webview owns the schema). */
  getFoldState(): Promise<{ fold_state: unknown }> {
    return this.get<{ fold_state: unknown }>("/layout/fold-state");
  }

  saveFoldState(foldState: unknown): Promise<unknown> {
    return this.post<unknown>("/layout/fold-state", { fold_state: foldState });
  }

  /**
   * Mirror a graph-webview failure into the project's operational log. The
   * daemon owns the record's level, component, and event code; the caller
   * supplies only the message.
   */
  logViewerError(message: string): Promise<unknown> {
    return this.post<unknown>("/log/viewer-error", { message });
  }

  judgeNode(label: string, verdict: string, feedback: string): Promise<unknown> {
    return this.post<unknown>(`/node/${encodeURIComponent(label)}/judge`, { verdict, feedback });
  }

  renameNode(label: string, newLabel: string): Promise<unknown> {
    return this.post<unknown>(`/node/${encodeURIComponent(label)}/rename`, { new_label: newLabel });
  }

  lockNode(label: string): Promise<unknown> {
    return this.post<unknown>(`/node/${encodeURIComponent(label)}/lock`);
  }

  unlockNode(label: string): Promise<unknown> {
    return this.post<unknown>(`/node/${encodeURIComponent(label)}/unlock`);
  }

  flagNode(label: string, reason: string): Promise<unknown> {
    return this.post<unknown>(`/node/${encodeURIComponent(label)}/flag`, { reason });
  }

  /** Clear a node's flag. `reason`, why it is cleared, is recorded with the
   *  clearing; the request carries a body only where there is one. */
  unflagNode(label: string, reason?: string, flagToken?: string): Promise<{ clear?: FlagClearReceipt }> {
    return this.post<{ clear?: FlagClearReceipt }>(
      `/node/${encodeURIComponent(label)}/unflag`,
      reason || flagToken !== undefined ? { reason, flag_token: flagToken } : undefined
    );
  }

  /** What a delete of this node would meet, without writing anything: the
   *  nodes that declare it and the number of stable nodes below the stable
   *  ones among them. A node the delete would refuse refuses the dry run too,
   *  as HTTP 400 with the delete's own sentence. */
  previewNodeDelete(label: string): Promise<NodeDeleteInventory> {
    return this.post<NodeDeleteInventory>(
      `/node/${encodeURIComponent(label)}/delete`,
      { dry_run: true }
    );
  }

  /** Delete a node as the human. The caller must have confirmed against
   *  `previewNodeDelete`, and passes `repair` where its inventory names
   *  dependents: each then loses its dependency on the node. Not reversible. */
  deleteNode(label: string, repair: boolean): Promise<NodeDeleteResult> {
    return this.post<NodeDeleteResult>(
      `/node/${encodeURIComponent(label)}/delete`,
      { repair: repair === true }
    );
  }

  /** A node smart-field save, on a node the user already has
   *  open — always an update, never a create, so `may_update` is not a caller
   *  decision to make here. Without it the daemon refuses an existing label. */
  updateNode(label: string, payload: Record<string, unknown>): Promise<unknown> {
    return this.post<unknown>("/node", { label, ...payload, may_update: true });
  }

  /** Amend retained draft prose without changing its resolution or products. */
  updateDraftText(
    draftHandle: string,
    payload: { field: "description" | "content"; value: string; expected_value?: string },
  ): Promise<{ field: "description" | "content"; value: string; detail: NodeDetailResponse }> {
    return this.post(`/draft/${encodeURIComponent(draftHandle)}/text`, payload);
  }

  markDraftResolution(draftHandle: string, payload: Record<string, unknown>): Promise<unknown> {
    return this.post<unknown>(`/draft/${encodeURIComponent(draftHandle)}/resolution`, payload);
  }

  annotateNode(label: string, content: string): Promise<unknown> {
    return this.post<unknown>(`/node/${encodeURIComponent(label)}/annotate`, { content });
  }

  /** The user's edit of a stable node's tags, a locked node's too: its tags
   *  plus `add`, less `remove`. Answers the node and `update` or `noop`. */
  editNodeTags(
    label: string,
    edit: { add?: string[]; remove?: string[] },
  ): Promise<{ node: unknown; operation: "update" | "noop" }> {
    return this.post(`/node/${encodeURIComponent(label)}/tags`, edit);
  }

  updateAnnotation(label: string, annotationId: number, content: string): Promise<unknown> {
    return this.post<unknown>(
      `/node/${encodeURIComponent(label)}/annotation/${encodeURIComponent(String(annotationId))}/update`,
      { content },
    );
  }

  deleteAnnotation(label: string, annotationId: number): Promise<unknown> {
    return this.post<unknown>(
      `/node/${encodeURIComponent(label)}/annotation/${encodeURIComponent(String(annotationId))}/delete`,
    );
  }

  sessions(limit = 20): Promise<SessionSummary[]> {
    return this.get<SessionSummary[]>(`/sessions?limit=${encodeURIComponent(String(limit))}`);
  }

  sessionDelegations(sessionId: string): Promise<Array<Record<string, unknown>>> {
    return this.get<Array<Record<string, unknown>>>(`/sessions/${encodeURIComponent(sessionId)}/delegations`);
  }

  sessionTurns(sessionId: string): Promise<Array<Record<string, unknown>>> {
    return this.get<Array<Record<string, unknown>>>(`/sessions/${encodeURIComponent(sessionId)}/turns`);
  }

  /** Open active-brief bindings for the attribution-resolution surface. */
  openBindings(): Promise<OpenBindingsResponse> {
    return this.get<OpenBindingsResponse>("/sessions/bindings");
  }

  /** Close one specific open active-brief binding on user evidence. Idempotent;
   *  returns the refreshed open-binding list. Human-only. */
  reapBinding(sessionId: string): Promise<ReapBindingResponse> {
    return this.post<ReapBindingResponse>("/sessions/reap-binding", { session_id: sessionId });
  }

  blame(label: string): Promise<BlameResponse> {
    return this.get<BlameResponse>(`/blame/${encodeURIComponent(label)}`);
  }

  async streamEvents(onEvent: (event: string, data: unknown) => void, signal: AbortSignal): Promise<void> {
    let response = await this.fetchImpl(`${this.baseUrl}/events`, {
      signal,
      headers: this.authHeaders(),
      redirect: this.redirect,
    });
    if (response.status === 401 && this.refreshConnection) {
      await response.body?.cancel();
      await this.refreshCredentials();
      response = await this.fetchImpl(`${this.baseUrl}/events`, {
        signal,
        headers: this.authHeaders(),
        redirect: this.redirect,
      });
    }
    if (!response.ok || !response.body) {
      await this.parseResponse<unknown>(response);
      return;
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (!signal.aborted) {
      const { value, done } = await reader.read();
      if (done) {
        return;
      }
      buffer += decoder.decode(value, { stream: true });
      const events = buffer.split("\n\n");
      buffer = events.pop() ?? "";
      for (const raw of events) {
        const parsed = parseSse(raw);
        if (parsed) {
          onEvent(parsed.event, parsed.data);
        }
      }
    }
  }

  private async get<T>(path: string, options?: RequestOptions): Promise<T> {
    return this.request<T>("GET", path, undefined, options);
  }

  private async post<T>(path: string, body?: unknown, options?: RequestOptions): Promise<T> {
    return this.request<T>("POST", path, body, options);
  }

  private async request<T>(
    method: string,
    path: string,
    body?: unknown,
    options?: RequestOptions,
  ): Promise<T> {
    const timeoutMs = options?.timeoutMs ?? this.timeoutMs;
    // Each attempt arms its own controller so the deadline is a *per-request*
    // budget covering that attempt's fetch and its body read. A 401 that lands
    // late in the window (a daemon restart mid-init is exactly the case the
    // token-rotation retry exists for) would otherwise leave the retry only the
    // residue of the first attempt's clock.
    let timer: ReturnType<typeof setTimeout> | undefined;
    const attempt = (headers: Record<string, string>): Promise<Response> => {
      const controller = new AbortController();
      timer = setTimeout(() => controller.abort(), timeoutMs);
      return this.fetchImpl(`${this.baseUrl}${path}`, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: controller.signal,
        redirect: this.redirect,
      });
    };
    try {
      const headers: Record<string, string> = {
        ...this.authHeaders(),
        ...options?.headers,
      };
      if (body !== undefined) {
        headers["content-type"] = "application/json";
      }
      let response = await attempt(headers);
      if (response.status === 401 && this.refreshConnection && options?.refreshCredentials !== false) {
        clearTimeout(timer);
        await response.body?.cancel();
        await this.refreshCredentials();
        const retryHeaders: Record<string, string> = {
          ...this.authHeaders(),
          ...options?.headers,
        };
        if (body !== undefined) {
          retryHeaders["content-type"] = "application/json";
        }
        response = await attempt(retryHeaders);
      }
      return await this.parseResponse<T>(response);
    } finally {
      clearTimeout(timer);
    }
  }

  private async refreshCredentials(): Promise<void> {
    if (!this.refreshConnection) {
      return;
    }
    if (!this.refreshInFlight) {
      this.refreshInFlight = (async () => {
        const connection = await this.refreshConnection!();
        this.baseUrl = normalizeBaseUrl(connection.baseUrl);
        this.token = connection.token;
        this.engineRecord = connection.recordedEngine;
        this.onCredentialRefresh?.(this);
      })().finally(() => {
        this.refreshInFlight = undefined;
      });
    }
    await this.refreshInFlight;
  }

  private async parseResponse<T>(response: Response): Promise<T> {
    const text = await response.text();
    const payload = parseJsonMaybe(text);
    if (!response.ok) {
      const detail = payload && typeof payload === "object" && "detail" in payload ? payload.detail : payload ?? text;
      throw new BackendHttpError(
        response.status,
        detail,
        formatBackendErrorMessage(detail, response.statusText)
      );
    }
    return (payload ?? {}) as T;
  }
}

/** A preview body's trust keys: each only when given. */
function trustBody(trust: SharingTrust): Record<string, string> {
  return {
    ...(trust.policy !== undefined ? { policy: trust.policy } : {}),
    ...(trust.prefer_source !== undefined ? { prefer_source: trust.prefer_source } : {}),
  };
}

/** A note's fields as a body gives them: each given one, an empty string among
 *  them, and no key for one not given. */
function noteBody(fields: SharingNoteFields): Record<string, string> {
  return {
    ...(fields.label !== undefined ? { label: fields.label } : {}),
    ...(fields.message !== undefined ? { message: fields.message } : {}),
  };
}

/** An apply's or a restore's `load_modified`, sent only where the user
 *  answered to load a checkpoint whose database was changed outside
 *  OpenPhysics. */
function loadModifiedBody(loadModified: boolean): Record<string, boolean> {
  return loadModified ? { load_modified: true } : {};
}

/** An operation body's `client_request_id`, which the progress snapshot echoes;
 *  nothing where the caller gives none. */
function requestIdBody(clientRequestId: string | undefined): Record<string, string> {
  return clientRequestId === undefined ? {} : { client_request_id: clientRequestId };
}

function parseSse(raw: string): { event: string; data: unknown } | undefined {
  let event = "message";
  const dataLines: string[] = [];
  for (const line of raw.split(/\r?\n/)) {
    if (line.startsWith("event:")) {
      event = line.slice("event:".length).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice("data:".length).trimStart());
    }
  }
  if (!dataLines.length) {
    return undefined;
  }
  const text = dataLines.join("\n");
  return { event, data: parseJsonMaybe(text) };
}

/** Keep all connection identity and request construction on the same URL form. */
function normalizeBaseUrl(baseUrl: string): string {
  return baseUrl.replace(/\/+$/, "");
}

function parseJsonMaybe(text: string): unknown {
  if (!text.trim()) {
    return undefined;
  }
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

function formatBackendErrorMessage(detail: unknown, fallback: string): string {
  const text = flattenBackendError(detail);
  return text || fallback || "OpenPhysics engine request failed.";
}

function flattenBackendError(detail: unknown): string {
  if (detail === undefined || detail === null) {
    return "";
  }
  if (typeof detail === "string") {
    return detail.trim();
  }
  if (typeof detail === "number" || typeof detail === "boolean") {
    return String(detail);
  }
  if (detail instanceof Error) {
    return detail.message.trim();
  }
  if (Array.isArray(detail)) {
    return detail.map(flattenBackendError).filter(Boolean).join("; ");
  }
  if (typeof detail === "object") {
    const record = detail as Record<string, unknown>;
    const preferredKeys = ["message", "detail", "error", "reason", "note"];
    const preferred = preferredKeys
      .map(key => flattenBackendError(record[key]))
      .filter(Boolean);
    if (preferred.length) {
      return preferred.join("; ");
    }
    const entries = Object.entries(record)
      .map(([key, value]) => {
        const formatted = flattenBackendError(value);
        return formatted ? `${key}: ${formatted}` : "";
      })
      .filter(Boolean);
    return entries.join("; ");
  }
  return String(detail);
}
