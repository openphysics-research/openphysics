import type {
  FlagSource,
  KnowledgeSourceStrictness,
  Provider,
  ReadinessSeverity,
  ReadinessStatus,
  TargetState,
  TargetType,
  Verdict,
} from "./generated/vocab";
import type { AssistantOrchestrator } from "./vocabLabels";
import type { GraphHierarchyPayloadV1 } from "./webview/graph/hierarchyTypes";

// Keep the host response contract tied to the frozen, renderer-neutral
// hierarchy wire types.  The graph panel and webview can import this alias
// from the extension boundary without maintaining a second DTO definition.
export type { GraphHierarchyPayloadV1 } from "./webview/graph/hierarchyTypes";

export interface HealthResponse {
  ok: boolean;
  initialized: boolean;
  /** The daemon process's id and port, where a daemon process answers. */
  pid?: number;
  port?: number;
  /** Salt for `project_fingerprint`; fresh on every response. */
  fingerprint_salt: string;
  /** sha256(salt + NUL + normcased realpath of the project root). */
  project_fingerprint: string;
  db_path?: string;
}

export interface GraphNode {
  label: string;
  uid?: string;
  description?: string;
  status: string;
  review_state?: string;
  flagged?: boolean;
  flag_reason?: string | null;
  flag_source?: FlagSource | null;
  flag_source_label?: string | null;
  flag_inherited_from?: string | null;
  dependencies?: string[];
  tags?: string[];
  created_at?: string;
  updated_at?: string;
  paper_references?: string[];
  target_id?: string | null;
  /** Statement excerpt (460-char word-boundary truncation) for workbench dependency cards. */
  content_preview?: string;
  x?: number | null;
  y?: number | null;
  draft_handle?: string | null;
  draft_resolution_state?: string | null;
  draft_target_labels?: string[];
  /** Ids of the node-edit proposals standing against this subject. Absent or
   *  empty when none are pending. Carried on stable nodes and prenode rows. */
  pending_proposals?: number[];
  /** Prenode/Stage rows only: a product of the Stage changed, was deleted, or
   *  was recorded on it since its narrative was last written. */
  stale?: boolean;
  /** Prenode/Stage rows only: which products went stale, and how. */
  stale_products?: StaleProduct[];
}

/** One product a Stage's narrative no longer accounts for: `moved` still exists
 *  and changed, or was recorded on the Stage, since the narrative was last
 *  written (so it is navigable by `label`); `vanished` was deleted and has no
 *  live node. `uid` is the product's identity, `label` its current label (`null`
 *  once it is deleted) and `label_snapshot` the label it was recorded under. An
 *  engine older than the extension sends neither `uid` nor `label`. */
export interface StaleProduct {
  uid?: string;
  label?: string | null;
  label_snapshot: string;
  reason: "moved" | "vanished";
}

export interface GraphEdge {
  label: string;
  depends_on: string;
}

/** Target-card fields captured in the same read transaction as `/graph`. */
export interface GraphTargetSummary {
  id: string;
  label: string;
  state: string;
  deliverables: string[];
  stageCount: number;
}

export interface GraphResponse {
  nodes: GraphNode[];
  edges: GraphEdge[];
  hierarchy: GraphHierarchyPayloadV1;
  targets: GraphTargetSummary[];
}

/** Atomic host → graph-webview replacement batch.
 *
 * A hierarchy replacement is carried in the same message as its node delta so
 * a new stable node and the Stage that owns it can never be rendered against
 * different snapshots.  It is omitted when the hierarchy identity is stable.
 */
export interface GraphDeltaMessage {
  type: "graph-delta";
  added: GraphNode[];
  changed: GraphNode[];
  removed: string[];
  hierarchy?: GraphHierarchyPayloadV1;
  /** Target-card metadata captured with the same `/graph` snapshot. */
  targets?: GraphTargetSummary[];
}

export interface ReadyCheck {
  id: string;
  label: string;
  status: ReadinessStatus;
  severity: ReadinessSeverity;
  message: string;
  setup_action_id?: string | null;
  /** How a person fixes it; null where the check has none. */
  remedy?: string | null;
}

export interface ReadinessResponse {
  project_root: string;
  provider: string | null;
  overall_status: string;
  checks: ReadyCheck[];
  setup_actions: SetupAction[];
}

/** One open active-brief binding. `idless` is a `seq:`-keyed binding whose
 *  subagent call carried no injected per-subagent id; `reported` is whether a
 *  report communication references the brief. */
export interface OpenBinding {
  session_id: string;
  brief_id: string;
  started_at: string;
  idless: boolean;
  reported: boolean;
}

export interface OpenBindingsResponse {
  open_bindings: OpenBinding[];
}

/** `POST /sessions/reap-binding` result: `reaped` is whether a row was closed
 *  (idempotent), `open_bindings` the refreshed list. */
export interface ReapBindingResponse {
  ok: boolean;
  reaped: boolean;
  open_bindings: OpenBinding[];
}

export interface SetupAction {
  id: string;
  label: string;
  provider: string;
  requires_confirmation: boolean;
  /** What running the action changes, shown where it is confirmed; absent
   *  from an engine that serves none. */
  description?: string | null;
}

/** Serialized ProviderCapabilities dataclass. Other fields (skills,
 *  native_delegation, …) are carried but untyped here; the staffing panel reads
 *  only the model/effort dropdown candidate lists. */
export interface ProviderCapabilities extends Record<string, unknown> {
  /** Model ids the staffing UI offers as a dropdown; empty ⇒ no model control. */
  model_candidates?: string[];
  /** Effort levels the staffing UI offers; empty ⇒ no effort control. */
  effort_candidates?: string[];
  /** Effort levels per model id, where the provider's levels vary by model;
   *  a row whose model is a key here gets that list instead of
   *  `effort_candidates`. */
  effort_candidates_by_model?: Record<string, string[]>;
  /** Staffing presets the panel offers, cheapest first; applied through
   *  `POST /settings/staff/preset`. */
  staffing_presets?: StaffingPreset[];
  /** The character a human types before a skill name on this harness, as the
   *  installed version spells it; empty from a daemon that predates it. */
  skill_command_prefix?: string;
  /** The probed harness version, empty when unknown. */
  harness_version?: string;
  /** The major the adapter renders for; 0 for a harness that probes nothing. */
  harness_major?: number;
  /** Whether a parsed version banner backs `harness_major`. */
  harness_version_verified?: boolean;
}

/** One staffing preset: a layout of the subagent roles over model and effort. */
export interface StaffingPreset {
  id: string;
  label: string;
  description?: string;
  assignments: Record<string, { model: string; effort: string }>;
}

export interface ProviderCapabilitiesResponse {
  provider: string | null;
  capabilities: ProviderCapabilities;
  /** The preset the roster currently matches, or null for a custom layout. */
  staffing_preset_current?: string | null;
  model_effort_resolution?: Record<string, unknown>;
  setup_actions: SetupAction[];
}

export interface CapabilityReport {
  capability_id: string;
  display_name: string;
  /** One-line, user-facing summary of what the capability does (available-state hover hint). */
  description?: string;
  enabled: boolean;
  /** Host-screened: false when a required host dependency is absent. */
  available?: boolean;
  /** Reason the capability is unavailable (the blocking readiness message). */
  unavailable_reason?: string;
  definition?: Record<string, unknown>;
  readiness_checks?: ReadyCheck[];
}

export interface SkillManifest {
  provider?: string;
  manifest?: Record<string, unknown>;
  created_at?: string;
  render_targets?: Array<Record<string, unknown>>;
  [key: string]: unknown;
}

export interface DaemonConnection {
  baseUrl: string;
  source: "override" | "lock" | "spawned";
  initialized?: boolean;
  token?: string;
  recordedEngine?: RecordedEngineIdentity;
}

export interface RecordedEngineIdentity {
  pid: number;
  startedAt: string;
}

export interface GraphCounts {
  nodes: number;
  edges: number;
  byStatus: Record<string, number>;
  flagged: number;
}

/**
 * Slow, composite host readiness as published by the extension coordinator.
 * `readiness` and `capabilities` are retained for display while stale, but
 * host-derived actions may rely on them only when `current` is true.
 */
export interface ExtensionHostState {
  connectionGeneration: string | number;
  applicability: {
    initializedResearchProject: boolean;
    authoringMode: boolean;
  };
  epoch: number;
  loading: boolean;
  current: boolean;
  stale: boolean;
  disconnected: boolean;
  readiness?: ReadinessResponse;
  capabilities?: readonly CapabilityReport[];
  completedAt?: number;
  error?: string;
}

export interface ExtensionSnapshot {
  connected: boolean;
  connection?: DaemonConnection;
  health?: HealthResponse;
  graph?: GraphResponse;
  graphCounts?: GraphCounts;
  readiness: ReadyCheck[];
  /** Worst status across all readiness rows; drives the status-bar warning. */
  readinessOverall?: string;
  settings?: Record<string, unknown>;
  provider?: ProviderCapabilitiesResponse;
  capabilities: CapabilityReport[];
  skillManifests: SkillManifest[];
  /** At least one state read failed and this snapshot is holding its fallback:
   *  the connection is up but the picture is incomplete. */
  degraded?: boolean;
  lastError?: string;
  /** Slow host state has an independent lifecycle and is never erased by a
   * fast connection/graph/settings snapshot update. */
  host: ExtensionHostState;
}

export type NodeFlagSummary = Pick<GraphNode, "label" | "flagged" | "flag_source" | "flag_source_label" | "flag_inherited_from">;

export interface NodeDetailResponse {
  node?: GraphNode & Record<string, unknown>;
  flag_token?: string | null;
  annotations?: Array<Record<string, unknown>>;
  provenance?: Array<Record<string, unknown>>;
  flag_history?: Array<Record<string, unknown>>;
  change_history?: Array<Record<string, unknown>>;
  dependency_details?: Array<Record<string, unknown>>;
  dependent_details?: Array<Record<string, unknown>>;
  draft_handle?: string | null;
  draft_resolution_state?: string | null;
  draft_target_labels?: string[];
  [key: string]: unknown;
}

export interface SessionSummary {
  session_id: string;
  display_name?: string | null;
  session_kind?: string;
  provider?: string | null;
  model?: string | null;
  started_at?: string;
  ended_at?: string | null;
  role_attribution?: string | null;
  role_attribution_confidence?: string | null;
  current_turn_started_at?: string | null;
  attribution_status?: string;
  change_count?: number;
  created_count?: number;
  brief_id?: string | null;
  [key: string]: unknown;
}

export interface BlameResponse {
  label: string;
  node_id: number;
  created?: Record<string, unknown> | null;
  last_modified?: Record<string, unknown> | null;
}

export type StaffSlot = "main" | "subagent";

export interface StaffMember {
  uid: string;
  slot: StaffSlot;
  enabled: boolean;
  roles: string[];
  model?: string | null;
  effort?: string | null;
}

export type StaffConfig = StaffMember[];

export interface RoleDescriptor {
  role_id: string;
  display_name: string;
  display_order: number;
  must_be_main: boolean;
  can_orchestrate: boolean;
  /** Critic roles only: the author role this Critic reviews. Critics are induced, not user-staffed. */
  reviews?: string | null;
}

export interface InducedCritic {
  uid: string;
  key: string;
  roles: string[];
  model: string | null;
  effort: string | null;
  enabled: boolean;
}

export interface StaffInductionPreview {
  induced_critics: InducedCritic[];
  errors: { code: string; message: string }[];
}

export interface ProjectGuidanceEntry {
  id: string;
  title?: string | null;
  content: string;
  enabled: boolean | number;
  ordering?: number;
  created_at?: string;
  updated_at?: string;
  author_kind?: "human" | "agent" | string;
  author_role?: string | null;
  tags?: string[];
}

export interface ProjectGuidanceResponse {
  guidance_id: string;
  rendered_path: string;
  entries: ProjectGuidanceEntry[];
  /** Set by an engine whose save takes a body that names what it changes. */
  named_saves?: boolean;
}

/** An entry of a guidance save: its id and the fields the save changes. A new
 *  entry carries `content` and `enabled`. `audience` names the entry's
 *  audience in place of its tags (`main` or a role id), and the engine keeps
 *  the entry's other tags. */
export interface ProjectGuidanceSaveEntry {
  id: string;
  title?: string | null;
  content?: string;
  enabled?: boolean;
  audience?: string[];
}

/** The body of `POST /project-guidance`: the entries to add or change, the ids
 *  to delete, and ids that take the first places in their order. */
export interface ProjectGuidanceSave {
  entries?: ProjectGuidanceSaveEntry[];
  delete?: string[];
  order?: string[];
}

export interface SkillSourceBlockSummary {
  block_id: string;
  kind: string;
  role_id?: string | null;
  display_name?: string;
  path?: string | null;
  relative_path?: string;
  raw_hash: string;
  word_count: number;
  role_summary?: string | null;
}

export interface SkillFragmentSummary {
  fragment_id: string;
  kind: string;
  display_name: string;
  path?: string | null;
  relative_path?: string;
  raw_hash: string;
  word_count: number;
}

export interface SkillSourceTree {
  skill_blocks: SkillSourceBlockSummary[];
  fragments: Record<string, SkillFragmentSummary[]>;
}

/**
 * Detail of either a skill block or a fragment, distinguished by `kind_class`.
 * Skill-block detail carries the v1 fields plus `kind_class === "skill_block"`;
 * fragment detail carries `fragment_id`, `display_name`, and the kind-specific
 * metadata bag.
 */
export interface SkillSourceBlockDetail {
  kind_class: "skill_block" | "fragment";
  kind: string;
  body: string;
  metadata: Record<string, unknown>;
  path?: string | null;
  relative_path?: string;
  raw_hash: string;
  word_count: number;
  // skill-block specific
  block_id?: string;
  role_id?: string | null;
  display_name?: string;
  role_summary?: string | null;
  // fragment specific
  fragment_id?: string;
}

export interface SkillStateSubscriptionDoc {
  fragment_id: string;
  bare_name: string;
  display_name: string;
  purpose: string;
  producer: string;
  scope_inputs: string[];
  availability: string;
  output_budget: number;
  formatter: string;
}

export interface SkillAuthoringFragment {
  kind: string;
  id: string;
  display_name: string;
  summary: string;
  source_path?: string;
}

export interface SkillAuthoringSkillBlock {
  kind: "role" | "capability" | "canon";
  id: string;
  display_name: string;
  summary: string;
  source_path?: string | null;
}

export interface SkillAuthoringTool {
  id: string;
  display_name: string;
  summary: string;
  // Flat user-facing alias for capability tools; the capability's
  // ``provides_tools`` frontmatter references this name rather than the
  // namespaced ``id``. Absent for non-capability tools.
  capability_tool_name?: string;
  capability_owner?: string;
}

export interface SkillAuthoringStateSubscription {
  id: string;
  display_name: string;
  summary: string;
  source_path: string;
}

export interface SkillAuthoringSubstitution {
  token: string;
  summary: string;
  owning_capability: string | null;
}

export interface SkillSubstitution {
  token: string;
  owning_capability: string | null;
  summary: string;
  source_callable?: string | null;
  formatter?: string | null;
  current_value?: string | null;
  error?: string | null;
}

/**
 * The daemon's built-in authored roots. Each value is workspace-relative when
 * the root sits inside the workspace (a source checkout) and absolute
 * otherwise — the same convention the catalog's `source_path` entries follow.
 */
export interface SkillAuthoringSourceRoots {
  skill_source?: string;
  schemas?: string;
}

export interface SkillAuthoringCatalog {
  registry_revision: number;
  fragments: SkillAuthoringFragment[];
  skill_blocks: SkillAuthoringSkillBlock[];
  tools: SkillAuthoringTool[];
  state_subscriptions: SkillAuthoringStateSubscription[];
  substitutions: SkillAuthoringSubstitution[];
  source_roots?: SkillAuthoringSourceRoots;
}

export interface SkillBlockReference {
  block_id: string;
  kind: "role" | "capability";
  role_id?: string;
  capability_id?: string;
  display_name: string;
  field: string;
}

export interface SkillDiagnostics {
  ok: boolean;
  source_validation: Array<Record<string, unknown>>;
  current: Record<string, unknown>;
  /** Present only on a read that asked for it: five extra compositions over
   *  hard-coded staffing fixtures, which the workshop requests when its
   *  fixture-matrix section is opened. */
  fixture_matrix?: Array<Record<string, unknown>>;
  stale_summary: Record<string, unknown>;
  latest_manifest?: SkillManifest | null;
  generated_at?: string;
}

export interface SkillArtifactPreview {
  manifest_id?: string;
  target_id?: string;
  destination?: string;
  artifact_kind?: string;
  bundle_id?: string;
  content_hash?: string;
  content: string;
}

export interface SkillArtifactDiffTarget {
  target_id?: string;
  bundle_id?: string;
  destination?: string;
}

export interface SkillArtifactDiff {
  target_id?: string;
  destination?: string;
  artifact_kind?: string;
  bundle_id?: string;
  current_content: string;
  persisted_content: string;
  current_hash?: string;
  persisted_hash?: string;
  in_sync: boolean;
  available_targets: SkillArtifactDiffTarget[];
}

// ---- Wizard + target REST shadow types ----

export type { KnowledgeSourceStrictness, ReadinessSeverity, ReadinessStatus };

export type WizardProvider = Provider;

export type VerdictThreshold = Verdict;

export interface WizardDraft {
  provider?: WizardProvider;
  assistant_orchestrator?: AssistantOrchestrator;
  research_question?: string;
  conventions?: string | string[];
  capabilities?: Record<string, boolean | Record<string, unknown>>;
  make_plan_if_none_present?: boolean;
  knowledge_source_strictness?: KnowledgeSourceStrictness;
  max_rounds?: number;
  verdict_threshold?: VerdictThreshold;
}

/** Codex hook registration and per-hook approval, as the wizard state reports
 *  it. Codex approves hooks in its own settings, so OpenPhysics can register
 *  them and count them but never approve them. */
export interface CodexHooksState {
  /** Whether the OpenPhysics hook entries are written into the Codex config. */
  registered: boolean;
  approved: number;
  total: number;
  verdict: "trusted" | "untrusted" | "unknown";
  /** Whether `integration.serial_dispatch` is on — the degraded mode that runs
   *  without hooks. */
  sequential_active: boolean;
}

/** What `POST /project/initialize` answers with: the health payload of the
 *  now-initialized project, plus the validation envelope when the draft was
 *  refused. */
export type InitializeResponse = HealthResponse & {
  ok?: boolean;
  errors?: Array<{ field: string; message: string }>;
};

/** `GET /project/initialize/progress`: the daemon's snapshot of the
 *  initialization it is running, or the completed run's retained outcome. */
export interface InitProgress {
  active: boolean;
  stage?: string;
  done_items?: number;
  total_items?: number;
  client_request_id?: string;
  outcome?: InitializeResponse | WizardCommitResponse;
}

export interface WizardStatePayload {
  /** False once Finish Setup has run; the bootstrap-complete signal. */
  wizard_active: boolean;
  /** `{path, build_policy}` entries copied into the import folder. */
  onboarded_files?: OnboardItem[];
  /** Imported chat transcripts (one entry per submitted share link). */
  onboarded_transcripts?: TranscriptImportOutcome[];
  /** Served only while the provider is codex. */
  codex_hooks?: CodexHooksState;
}

/** Verdict for one pasted share link (`POST /wizard/share-link/prefetch`). */
export interface ShareLinkPrefetchResult {
  url: string;
  canonical_url: string | null;
  source: string | null;
  status: "ok" | "unsupported" | "error";
  title: string | null;
  error: string | null;
}

/** One share link's import outcome (`POST /literature/import`), and the
 *  manifest row it becomes. An already-imported conversation comes back as
 *  `duplicate` instead of being imported again. */
export interface TranscriptImportOutcome {
  build_policy?: string;
  share_url: string;
  /** The URL as submitted, before canonicalization — what a caller holding
   *  staged rows keys on to match this outcome. */
  input_url?: string;
  source?: string;
  status: "imported" | "failed" | "unsupported" | "duplicate";
  title?: string;
  dir?: string;
  transcript?: string;
  raw?: string;
  error?: string;
}

/** The user's build-upon stance on an onboarded item or catalog paper. */
export type BuildPolicy = "buildable" | "do_not_build";

/** An imported file/folder as the manifest records it (project-relative
 *  `path`), and the Literature panel's staged row before import (source
 *  path). */
export interface OnboardItem {
  path: string;
  build_policy: BuildPolicy;
}

/** Compact catalog row from `GET /literature/state` (the list projection). */
export interface LiteraturePaperRow {
  paper_id: string;
  paper_key: string;
  identifiers: {
    inspire_texkey: string | null;
    arxiv_id: string | null;
    doi: string | null;
  };
  title: string | null;
  publication_year: number | null;
  tier: number;
  build_policy: BuildPolicy;
  eq_index_status: string | null;
  tags: string[];
  relevance: string | null;
  folder: string | null;
  first_three_authors: string[];
  author_count: number;
  added_at: string | null;
  updated_at: string | null;
  /** Absolute path of `literature/<folder>/paper.pdf` when it is on disk. */
  local_pdf: string | null;
}

/** Everything the Literature panel renders (`GET /literature/state`). */
export interface LiteratureStatePayload {
  enabled: boolean;
  papers: LiteraturePaperRow[];
  count: number;
  files: OnboardItem[];
  transcripts: TranscriptImportOutcome[];
}

/** Per-entry outcome lists from `POST /literature/register`. */
export interface LiteratureRegisterOutcome {
  registered: Array<{
    identifier: string;
    paper_index: number;
    status: string;
    fetch_error?: string;
    fetch_warning?: string;
    paper?: Record<string, unknown>;
  }>;
  errors: Array<{ identifier: string; paper_index: number; error: string; type?: string }>;
  fetch_failures: Array<Record<string, unknown>>;
  count: number;
  error_count: number;
  fetch_failure_count: number;
}

/** `POST /literature/import` outcome — the rows this call touched. */
export interface LiteratureImportOutcome {
  files: OnboardItem[];
  /** Source paths that could not be copied, with the per-item reason. */
  skipped?: { path: string; error: string }[];
  transcripts: TranscriptImportOutcome[];
}

/** `GET /literature/import/progress`: the import running on the daemon, for
 *  a panel drawing the copy. `path` names the source being copied with its
 *  per-item file counter; `url` the share link being fetched, which has no
 *  counter. */
export interface ImportProgress {
  active: boolean;
  client_request_id?: string;
  path?: string;
  url?: string;
  done_items?: number;
  total_items?: number;
}

/** `POST /literature/material-remove` outcome: what happened to the seed
 *  target — deleted with the copy, kept with the reference cleared, or none
 *  referenced it. */
export interface MaterialRemoveOutcome {
  kind: "document" | "transcript";
  key: string;
  target: "deleted" | "unlinked" | "none";
}

/** A Literature-panel staged share-link row: host-held prefetch lifecycle
 *  state. */
export interface ShareLinkRow {
  url: string;
  status: "fetching" | "ok" | "unsupported" | "error";
  build_policy: BuildPolicy;
  title?: string;
  source?: string;
  error?: string;
}

export interface WizardCommitResponse {
  ok: boolean;
  errors?: WizardValidationIssue[];
}

export interface WizardValidationIssue {
  field: string;
  message: string;
}

export interface WizardValidationResponse {
  ok: boolean;
  normalized: Record<string, unknown>;
  errors: WizardValidationIssue[];
  suggestions: WizardValidationIssue[];
}

export interface TargetRow {
  id: string;
  label: string;
  type: TargetType;
  deliverables: string[];
  suggested_stages: string[];
  suggested_nodes: string[];
  suggested_artifacts: string[];
  one_off_instructions: string[];
  make_plan_if_none_present: boolean;
  state: TargetState;
  active: boolean;
  dependencies: string[];
  /** Whether an open current-revision brief makes a subagent's work on this
   *  target real — the store's own edit gate, served on the row because the
   *  dashboard cannot see briefs. `inflight` with every report in is false.
   *  Present on `GET /targets` rows; a write's returned row omits it. */
  dispatch_in_motion?: boolean;
  /** An `inflight` target with no dispatch in motion whose loop's closing
   *  report came back incomplete and is not blocked; the card reads
   *  "incomplete report" in place of the state. Present on `GET /targets`
   *  rows from an engine that serves it. */
  incomplete_report?: boolean;
  /** Staged agent patch awaiting user review, or null. `edit_token` names the
   *  staged edit; an accept or a reject carries it. Absent from an engine
   *  that does not serve it. */
  pending_edit: {
    fields: Record<string, unknown>;
    proposed_at: string | null;
    actor: string;
    edit_token?: string;
  } | null;
  created_at: string;
  last_modified_at: string;
  /** Present only on the row a *write* returns, when that write bumped the
   *  target's revision: a substantive content edit on a revision with produced
   *  work supersedes the
   *  prior revision's briefs/reports/(pre)nodes. Names what was superseded so
   *  the editor can resolve that work deliberately. Never on a read row. */
  revision_warning?: string;
}

/** One domain failure on a target write: a message the panel surfaces. */
export interface TargetError {
  message: string;
}

export interface TargetEnvelope {
  ok: boolean;
  target?: TargetRow;
  errors?: TargetError[];
}

/** `POST /target/{id}/bless-dispatch` records an allowance for one refusal. */
export type DispatchBlessingResponse =
  | { ok: true; refusal_id: string; role_set: string; revision: number }
  | { ok: false; errors?: TargetError[] };

/** One prenode husk a target delete takes with it. */
export interface TargetDeleteHusk {
  /** The husk's `draft:` handle, which is its node label. */
  label: string;
  uid: string;
}

/** One Stage a target delete takes with it, with the products its resolution
 *  rows recorded — nodes already gone, named by the rows that go now. */
export interface TargetDeleteStage {
  draft_handle: string;
  uid: string;
  resolution_state: string;
  products: Array<{ label: string; uid: string }>;
}

/** What a target delete removes besides the target row. The dry run and the
 *  delete carry the same inventory, so the confirmation lists exactly what the
 *  delete then takes. */
export interface TargetDeleteRemovals {
  husks: TargetDeleteHusk[];
  stages: TargetDeleteStage[];
}

export interface TargetDeleteResponse {
  ok: boolean;
  id?: string;
  /** The deleted row's label, snapshotted before the row was removed. */
  label?: string;
  deleted?: boolean;
  /** True on a dry run, which wrote nothing. */
  dry_run?: boolean;
  removes?: TargetDeleteRemovals;
  errors?: TargetError[];
}

/** One node that declares the node a delete names: a stable node, or an open
 *  draft (`status` `prenode`). The origin prenode of a closed draft is never
 *  one. */
export interface NodeDeleteDependent {
  label: string;
  status: string;
}

/** `POST /node/{label}/delete` with `dry_run: true`, which writes nothing.
 *  `dependents` are the nodes that block a plain delete, in label order;
 *  `downstream` is the number of stable nodes below the stable ones among
 *  them. A refusal the delete would give answers the dry run as HTTP 400, the
 *  one for a missing `repair` apart. */
export interface NodeDeleteInventory {
  dry_run: true;
  /** The node's stored label. */
  label: string;
  dependents: NodeDeleteDependent[];
  downstream: number;
}

/** `POST /node/{label}/delete`: the serialized `DeleteResult`. */
export interface NodeDeleteResult {
  deleted_label: string;
  /** The stable dependents the delete rewrote and flagged. */
  affected_dependents: string[];
  affected_drafts?: string[];
  warnings: string[];
}

/** The messages of a rejected target write, joined for a one-line surface.
 *  Empty when the envelope carried none, so each caller keeps its own
 *  action-specific fallback. */
export function targetErrorText(errors?: TargetError[]): string {
  return (errors || []).map((error) => error.message).join("; ");
}

// ---- Node-edit proposals ----

/** The node fields a proposal may carry. `content` and `description` are
 *  strings; the rest are string lists. */
export const PROPOSAL_FIELDS = [
  "content",
  "description",
  "dependencies",
  "variables_introduced",
  "variables_used",
  "assumptions",
] as const;

export type ProposalField = (typeof PROPOSAL_FIELDS)[number];

/** One pending node-edit proposal, as `GET /proposals` serves it.
 *
 *  `proposed` carries only the fields the proposer named; `current` carries the
 *  subject's live values for exactly those fields, so the panel diffs the pair
 *  without a second read. `subject` is the live handle (a stable label or a
 *  `draft:` prenode handle); `subject_label_snapshot` is what it was called
 *  when the proposal was written. */
export interface NodeEditProposal {
  id: number;
  subject_kind: "node" | "prenode";
  subject: string;
  subject_label_snapshot: string;
  proposer: string;
  rationale: string;
  created_at: string;
  /** The subject moved since the proposal was written; accept will refuse. */
  stale: boolean;
  proposed: Partial<Record<ProposalField, unknown>>;
  current: Partial<Record<ProposalField, unknown>>;
  /** The subject's flag: `direct` (a flag of its own), `inherited`, or null
   *  when unflagged, and null for a prenode. Absent from an older engine's
   *  entry, which a caller tells apart from null. */
  subject_flag?: FlagSource | null;
  /** The reason of the subject's own flag; null unless `subject_flag` is
   *  `direct`, and null where that flag has no reason. */
  subject_flag_reason?: string | null;
  subject_flag_inherited_from?: string | null;
  subject_flag_token?: string | null;
}

export interface FlagClearReceipt {
  outcome: "cleared" | "noop";
  flag_inherited_from: string | null;
  released: string[];
  unflagged: string[];
  reopened: string[];
}

/** `POST /proposal/{id}/accept` and `/reject`. A refusal (stale subject, gone,
 *  locked) arrives as `{ok:false}` with the messages. */
export interface ProposalEnvelope {
  ok: boolean;
  node?: GraphNode & Record<string, unknown>;
  accept?: "accepted";
  clear?: FlagClearReceipt;
  errors?: TargetError[];
}

// ---- Attention inbox + activity pulse / audit ----

/** A deep-link descriptor on an attention item; `kind` selects the surface. */
export interface AttentionDeepLink {
  kind: "target" | "node" | "guidance" | "readiness" | "settings" | "sharing" | string;
  target_id?: string;
  label?: string;
  entry_id?: string;
  /** `readiness` links: which check raised the item. Two unrelated families
   *  share the kind, and they resolve on different surfaces. */
  check_id?: string;
  /** `settings` links: the dotted config path the item names. */
  path?: string;
  /** `sharing` links: the origin whose history the item opens. */
  origin_id?: string;
}

/**
 * One daemon-derived inbox item (`service.get_attention`). Ids are stable and
 * derivation-based (`flag:<label>`, `target_draft:<id>`, …) so the frontend can
 * reconcile by id rather than clear-and-rebuild. Two items are the exception,
 * composed client-side and never served here: the daemon's own absence, and a
 * frontend/backend version mismatch.
 */
export interface AttentionItem {
  id: string;
  tier: number;
  type: string;
  title: string;
  /** Optional expandable detail prose, revealed when the inbox row expands. */
  body?: string | null;
  deep_link: AttentionDeepLink;
  created_at: string | null;
  meta: Record<string, unknown> & { downstream_affected?: number };
  ackable: boolean;
}

export interface AttentionResponse {
  items: AttentionItem[];
  counts_by_tier: Record<string, number>;
  total: number;
  top_tier: number | null;
  /** Onboarding guidance (title + body), served regardless of first-run state
   *  so the dashboard's Help button can resurface it on demand. */
  next_steps?: { title: string; body: string };
  generated_at: string;
}

/** One `change_log` row as served by `GET /changes`. */
export interface ChangeRow {
  change_id: number;
  node_id: number | null;
  session_id: string | null;
  turn_id: string | null;
  node_label_snapshot: string | null;
  target_kind: "node" | "target" | "paper" | "config" | string;
  target_id: string | null;
  target_label_snapshot: string | null;
  operation: string;
  actor: "human" | "agent" | "system" | string;
  field: string | null;
  old_value: string | null;
  new_value: string | null;
  reason: string | null;
  created_at: string;
  attribution_status: "unattributed" | "ambiguous" | "probable" | "certain" | string;
  /** Present only on a collapsed cascade entry (`operation === "cascade"`, the
   *  pulse's `collapse_cascades` path): the propagation kind and the nodes it
   *  affected, for a one-line "«source» <verb> → N downstream affected" row. The
   *  anchor is carried in `node_label_snapshot`. */
  cascade_kind?: "flag" | "modify" | "delete" | "unverify" | "produce" | "verify" | "unflag" | null;
  cascade_affected?: string[];
  cascade_affected_count?: number;
  /** Present only on a collapsed multi-field edit: the fields one update changed,
   *  rendered inline as "updated «X» (a, b, c)". */
  updated_fields?: string[];
  /** Present only on a render-time collapsed config autosave run (the pulse's
   *  `collapseConfigAutosaveRuns`): how many adjacent same-path writes the row
   *  stands for, and when the run began. The log itself stays append-only —
   *  one row per autosave — this is display grouping only. */
  config_run_count?: number;
  config_run_started_at?: string;
  /** Present only on a judgment entry (`operation === "judgment_run"`, the
   *  pulse's `collapse_cascades` path): the session of the dispatch whose
   *  judgments it folds, null for a judgment no dispatch wrote. */
  run_session?: string | null;
  /** One item for each thing the entry judged, in the order first judged. */
  run_items?: JudgmentRunItem[];
  /** The nodes the entry's judgments verified that it did not judge. */
  run_verified_downstream?: number;
}

/** One thing a judgment entry judged, as its latest judgment in the entry left
 *  it. `ref` is what a link opens: a node's or a draft's label, a target's id
 *  for its completion, null for a file. */
export interface JudgmentRunItem {
  kind: "node" | "prenode" | "file" | "target_completion" | string;
  label: string | null;
  ref: string | null;
  verdict: string | null;
  effect: "verified" | "reviewed" | "flagged" | "recorded" | string;
  cleared_flag: boolean;
}

export interface ChangeGroup {
  key: string;
  label: string;
  count: number;
  change_ids: number[];
}

export interface ChangesResponse {
  changes: ChangeRow[];
  group_by?: string;
  groups?: ChangeGroup[];
}

export interface ImportProjectMdDiffEntry {
  field: string;
  current_value: unknown;
  new_value: unknown;
  action: "set" | "unchanged" | "invalid";
}

export interface TargetsChangedEvent {
  revision: number;
}

export interface WizardDraftChangedEvent {
  revision: number;
}

export interface ClusterQualityWarning {
  kind: string;
  detail?: string;
}

export interface ClusterNode {
  cluster_id: string;
  label: string;
  summary: string;
  member_ids: string[];
  parent_cluster_id: string | null;
  // Warnings persisted on the cluster row.
  quality_warnings: ClusterQualityWarning[];
  // Warnings the daemon derives on read (missing summary, stale/disconnected
  // membership, excessive overlap); served alongside the stored set.
  computed_quality_warnings: ClusterQualityWarning[];
}

export interface ClusterEdge {
  from_cluster_id: string;
  to_cluster_id: string;
  forward_count: number;
  reverse_count: number;
  direction: "forward" | "reverse" | "both";
}

export interface ClusterGraph {
  cluster_graph_id: string;
  clusters: ClusterNode[];
  edges: ClusterEdge[];
}

export interface ClusterGraphsResponse {
  cluster_graphs: ClusterGraph[];
}

// ---- Sharing -------------------------------------------------------------
//
// The payloads of the sharing routes, field for field. Reads return their
// payload directly; writes answer in the `{ok}` family, a refusal being
// `{ok: false, errors}` at HTTP 200.

export type SharingAudience = "personal" | "collaborators";

/** The closed set of optional scope keys. */
export type SharingScopeKey =
  | "preferences"
  | "user_notes"
  | "main_agent"
  | "restricted_literature"
  | "presentation"
  | "bookkeeping";

/** A checkpoint's arrival state. */
export type SharingArrivalState = "complete" | "arriving" | "invalid" | "unsupported";

/** One attached origin, as `GET /sharing/origins` lists it. */
export interface SharingOrigin {
  origin_id: string;
  label: string;
  audience: SharingAudience;
  format_version: number;
  scope_ceiling: SharingScopeKey[];
  /** The machine-local folder binding; null when none is bound. */
  folder: string | null;
  /** Whether the bound folder holds this origin's identity file now. */
  available: boolean;
  attached_at: string;
  /** When the discovery watcher last read the folder; null before the first read. */
  last_seen_at: string | null;
}

/** A checkpoint's note: its label and
 *  message, each with when it was last set and the collaborator name that set
 *  it. A field never set is `""` with a null time and name. A field whose time
 *  is later than the checkpoint's `created_at` changed after the Push. */
export interface SharingCheckpointNote {
  label: string;
  label_changed_at: string | null;
  label_changed_by: string | null;
  message: string;
  message_changed_at: string | null;
  message_changed_by: string | null;
}

/** The versions of the system that made a Push: the backend, and the
 *  frontend that spawned its daemon, null where none did (a bare CLI or MCP
 *  run). */
export interface SharingCreatedWith {
  backend: string;
  frontend: string | null;
}

/** One checkpoint file the origin holds, classified. The manifest-read fields
 *  are null unless the manifest verifies and parses; the note is the empty
 *  note where the origin holds none. */
export interface SharingCheckpointRow {
  checkpoint_id: string;
  arrival: SharingArrivalState;
  /** Why the checkpoint is not `complete`; null when it is. */
  detail: string | null;
  /** A `complete` checkpoint whose database is well-formed and does not hash to
   *  the value its manifest names: it appears to have been changed outside
   *  OpenPhysics, and a Pull, Move Base or restore of it asks first. */
  database_modified: boolean;
  /** The warning's text where `database_modified`; null otherwise. */
  database_warning: string | null;
  collaborator_name: string | null;
  created_at: string | null;
  created_with: SharingCreatedWith | null;
  /** The `full` provenance entries, in manifest order. */
  parents: string[] | null;
  /** Verified source roles, including unit-only edges. Older daemons omit this projection. */
  source_edges?: SharingSourceEdge[] | null;
  /** This workspace has a published or recorded attempt for this exact origin and ID. */
  locally_published?: boolean;
  scope: SharingScopeKey[] | null;
  note: SharingCheckpointNote;
}

export interface SharingCheckpointsResponse {
  origin_id: string;
  checkpoints: SharingCheckpointRow[];
}

/** A unit by its family and identity. The views a panel reads carry `name`
 *  beside it, the unit's display name; a
 *  manifest's provenance carries none. */
export interface SharingUnitRef {
  family: string;
  id: string;
  name?: string;
  /** On a preview's choice, the label the result gives a unit the workspace
   *  holds under another. */
  becomes?: string;
}

/** A unit a record's live reference names: the published field name, with `[]`
 *  stepping into list elements, and the unit with its display name. */
export interface SharingReference {
  field: string;
  family: string;
  id: string;
  name: string;
}

/** A substitution. A preview's and a draft's carry `from_name` and `to_name`;
 *  a preview's `continues` says whether the workspace holds `to`, a unit of the
 *  reader's the side's unit continues, rather than the unit arriving under it. */
export interface SharingSubstitution {
  family: string;
  from: string;
  to: string;
  from_name?: string;
  to_name?: string;
  continues?: boolean;
}

export interface SharingRemoval {
  family: string;
  id: string;
  decision: "kept_flagged" | "deleted";
  name?: string;
}

/** A unit disposition in the manifest's provenance shape; the event lists are
 *  absent when empty. A draft's carries `name`. */
export interface SharingUnitDisposition {
  family: string;
  id: string;
  name?: string;
  disposition: "retained" | "rejected";
  substitutions?: SharingSubstitution[];
  removals?: SharingRemoval[];
}

export type SharingSourceEdge = Pick<SharingProvenanceEntry,
  "source" | "kind" | "order" | "adopted_scope" | "considered_scope" | "considered_kind">;

export interface SharingProvenanceEntry {
  source: string;
  kind: "full" | "units";
  scope: SharingScopeKey[];
  units: SharingUnitDisposition[];
  /** Publication-local consideration order; zero names the event-free base. */
  order: number;
  /** A merged base/consideration entry carries all three role fields. */
  adopted_scope?: SharingScopeKey[];
  considered_scope?: SharingScopeKey[];
  considered_kind?: "full" | "units";
}

/** A checkpoint's database as its manifest names it: the hash and size of the
 *  compressed file in the origin, its size before compression, and the schema
 *  version the sender's build wrote it at. */
export interface SharingManifestDatabase {
  hash: string;
  size: number;
  raw_size: number;
  schema_version: number;
}

/** A manifest in its on-disk shape. The
 *  checkpoint's units, files and directories are in its database. */
export interface SharingManifest {
  format_version: number;
  origin: string;
  collaborator_name: string;
  created_at: string;
  scope: SharingScopeKey[];
  created_with: SharingCreatedWith;
  database: SharingManifestDatabase;
  /** The settings families' payloads the scope carries, by family. */
  settings: Record<string, Record<string, unknown>>;
  provenance: SharingProvenanceEntry[];
}

/** `GET /sharing/origins/{origin_id}/checkpoints/{checkpoint_id}`. */
export interface SharingCheckpointResponse extends SharingCheckpointRow {
  origin_id: string;
  /** Null unless the manifest verifies against its id and decodes. */
  manifest: SharingManifest | null;
}

/** `GET /sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/contents`. */
export interface SharingContents {
  origin_id: string;
  checkpoint_id: string;
  /** Each unit by its display name; `related`, the units its unit read lists
   *  as its references, each once, and none for a file or a directory. */
  units: Array<{ family: string; id: string; shape: string; name: string; related: Array<{ family: string; id: string }> }>;
  database_modified: boolean;
  database_warning: string | null;
}

/** `GET /sharing/workspace/unit`. */
export type SharingWorkspaceUnitResponse = Omit<SharingUnitResponse, "origin_id" | "checkpoint_id">;

/** `GET /sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/unit`. */
export interface SharingUnitResponse {
  origin_id: string;
  checkpoint_id: string;
  family: string;
  id: string;
  shape: "unit" | "file" | "directory";
  content: unknown;
  /** The units the record's live references name; empty for a file or a
   *  directory. */
  references?: SharingReference[];
  /** The materialization's the unit was read from, worded as the listing row
   *  words them; it carries them where a row whose `complete` came before the
   *  database changed does not. */
  database_modified: boolean;
  database_warning: string | null;
}

/** `GET /sharing/origins/{origin_id}/{pull,move-base}/choice`. */
export interface SharingPreviewChoiceResponse {
  preview_id: string;
  checkpoint_id: string;
  sides: Array<{
    side: string;
    role: string;
    family: string;
    id: string;
    shape: "unit" | "file" | "directory";
    content: unknown;
    references?: SharingReference[];
  }>;
}

export interface SharingPendingSource {
  pending_source_id: string;
  source: string;
  kind: "full" | "units";
  scope: SharingScopeKey[];
  revisit: boolean;
  research_published: boolean;
  considered_at: string;
  units: SharingUnitDisposition[];
}

/** `GET /sharing/origins/{origin_id}/draft`. */
export interface SharingDraft {
  origin_id: string;
  /** Null for an origin with no base; its `scope` is the scope it was adopted under. */
  base: { checkpoint_id: string; scope: SharingScopeKey[]; adopted_at: string | null } | null;
  /** The selection for the next Push. */
  scope: SharingScopeKey[];
  scope_ceiling: SharingScopeKey[];
  updated_at: string;
  pending_sources: SharingPendingSource[];
}

/** A Diff entry: `{family, id}` for a unit or directory family, with `fields`
 *  when changed; `{family, anchor, path}` for a file family. */
export interface SharingDiffEntry {
  family: string;
  id?: string;
  /** The entry's display name, read from the side holding it. */
  name?: string;
  fields?: string[];
  anchor?: Record<string, unknown> & { kind: string };
  path?: string;
  /** Native side references when alignment changes the displayed identity or family. */
  left_unit?: { family: string; id: string };
  right_unit?: { family: string; id: string };
}

export interface SharingDiffFamily {
  coverage: string;
  added: SharingDiffEntry[];
  removed: SharingDiffEntry[];
  changed: SharingDiffEntry[];
}

/** `GET /sharing/diff`: `added` is what `right` holds and `left` does not. */
export interface SharingDiffResponse {
  left: string;
  right: string;
  families: Record<string, SharingDiffFamily>;
  /** A checkpoint side's database was read though it does not hash to the
   *  value its manifest names; the warning's text then, one sentence per such
   *  side. */
  database_modified: boolean;
  database_warning: string | null;
}

export interface SharingError {
  message: string;
}

/** A domain refusal of any sharing write. */
export interface SharingRefusal {
  ok: false;
  errors: SharingError[];
}

/** `POST /sharing/origins/create` and `/attach`. */
export type SharingOriginWriteResponse =
  | { ok: true; origin: SharingOrigin; draft: SharingDraft }
  | SharingRefusal;

export interface SharingDetachWarning {
  checkpoint_id: string;
  message: string;
}

/** `POST /sharing/origins/{origin_id}/detach`. `warnings` holds one entry per
 *  attempt the detach dropped in `published`. */
export type SharingDetachResponse =
  | { ok: true; origin_id: string; detached: true; warnings: SharingDetachWarning[] }
  | SharingRefusal;

/** `POST /sharing/origins/{origin_id}/scope`. */
export type SharingScopeResponse = { ok: true; draft: SharingDraft } | SharingRefusal;

/** A note edit's fields: each given one is set, an empty string clearing it;
 *  one not given is left as it stands. */
export interface SharingNoteFields {
  label?: string;
  message?: string;
}

/** `POST /sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/note`. */
export type SharingNoteResponse =
  | { ok: true; origin_id: string; checkpoint_id: string; note: SharingCheckpointNote }
  | SharingRefusal;

export type SharingChoiceKind =
  | "addition"
  | "update"
  | "alternatives"
  | "field"
  | "relationship"
  | "non_ordered"
  | "removal"
  | "lock"
  | "review"
  | "label"
  | "support"
  | "overlap";

/** One decision a preview offers. `choice_id` is opaque: a client keys on it
 *  whole and passes it back unchanged. `selected` is the default or the answer
 *  given, null while the choice is unresolved, as a conflicting answer's choice
 *  is. `related` is the other unit a `support` or `overlap` choice names. */
export interface SharingChoice {
  labels?: string[];
  choice_id: string;
  kind: SharingChoiceKind | string;
  unit: SharingUnitRef;
  options: string[];
  /** Selection without an explicit answer, or null when one is required. */
  default?: string | null;
  selected: string | null;
  sources: string[];
  contribution: SharingUnitRef | null;
  fields: string[];
  related: SharingUnitRef | null;
  /** The incoming copies a selected `keep_both` keeps beside the workspace's
   *  unit, under the identities and names the plan gives them. */
  copies?: SharingUnitRef[];
  /** True on the `unit:` choice of a file the workspace holds whose family
   *  does not carry the renamed path a kept copy would take, so that it
   *  offers no `keep_both`. */
  keep_both_withheld?: boolean;
}

/** One participating copy's assessment in a node's trust selection. */
export interface SharingAssessmentCandidate {
  review_state: string | null;
  locked: boolean;
  /** Whether the copy's review applies: its node's content is the result's. */
  applies: boolean;
}

/** A node's selected assessment: the review
 *  state, lock and concern the result takes, the side whose review was
 *  selected, each participating copy's candidate, and the concern evidence the
 *  result keeps — a side's standing concern (`side`, `reason`) or a cause the
 *  operation itself raised (`cause`, `source`, `counterpart`). */
export interface SharingAssessment {
  review_state: string | null;
  reviewed_at?: string | null;
  reviewed_by?: string | null;
  locked: boolean;
  concern: { reason: string | null } | null;
  concerns: Array<{
    side?: string;
    reason?: string | null;
    cause?: string;
    source?: string;
    counterpart?: string;
  }>;
  selected: string | null;
  candidates: Record<string, SharingAssessmentCandidate>;
}

/** A non-ordered value the plan selected: its fields, the side selected, and
 *  each side's values. */
export interface SharingNonOrdered {
  fields: string[];
  selected: string | null;
  candidates: Record<string, Record<string, unknown>>;
}

/** The reconciliation plan. */
export interface SharingPlan {
  sources: string[];
  selections: Record<string, string>;
  substitutions: SharingSubstitution[];
  removals: SharingRemoval[];
  label_renames: Record<string, string>;
  /** By node uid. */
  assessments: Record<string, SharingAssessment>;
  /** By `<family>:<unit id>`. */
  non_ordered: Record<string, SharingNonOrdered>;
  /** By `<family>:<unit id>`, each in its family's published form. */
  writes: Record<string, unknown>;
  deletions: SharingUnitRef[];
  /** Each set of conflicting answers, by choice id: none of them applies, and
   *  their choices stay offered with no selection. */
  conflicts: string[][];
  /** Each unit whose label the result changes: an incoming unit's label
   *  rename, with the workspace's unit keeping the label it carried, and a
   *  unit the workspace holds that the result gives another label (`held`). */
  renames?: SharingRename[];
  /** The display name of each unit the maps above key, by `<family>:<unit id>`,
   *  a node of `assessments` as `node:<uid>`. */
  names?: Record<string, string>;
}

export interface SharingRename {
  family: string;
  id: string;
  from: string;
  to: string;
  held?: boolean;
  holder: SharingUnitRef | null;
}

/** An incoming side of a preview: its checkpoint and the collaborator name its
 *  manifest carries. */
export interface SharingSide {
  side: string;
  origin_id: string;
  checkpoint_id: string;
  collaborator_name: string;
}

export interface SharingComparison {
  research: string[];
  scopes: Record<string, string[]>;
  units: Array<{ family: string; id: string; checkpoints: string[] }>;
  ambiguous: boolean;
}

/** A preview's trust policy: `higher` is the
 *  default; `individual` offers each review disagreement as a `review:` choice. */
export type SharingTrustPolicy = "higher" | "lower" | "prefer_source" | "individual";

/** The trust policy a Pull or Move Base preview is prepared under. Each key is
 *  sent only when given; `prefer_source` names the preferred incoming side, by
 *  its label or its checkpoint id, under the `prefer_source` policy. */
export interface SharingTrust {
  policy?: SharingTrustPolicy;
  prefer_source?: string;
}

/** The agents running in the workspace when a Pull or Move Base preview was
 *  taken, and again when an apply refreshed it: each Goal `inflight`, by id and
 *  label, and each main session in a turn, by id. */
export interface SharingRunningAgents {
  goals: Array<{ id: string; label: string }>;
  main_sessions: string[];
}

/** A held Pull or Move Base preview. */
export interface SharingPreview {
  preview_id: string;
  operation: "pull" | "move_base";
  origin_id: string;
  checkpoint_id: string;
  base: string | null;
  scope: SharingScopeKey[];
  revisit: boolean;
  trust_policy: SharingTrustPolicy;
  /** The preferred incoming side under the `prefer_source` policy. */
  prefer_source: string | null;
  /** Why Resolve or Apply refreshed the preview: changed inputs, an install
   *  refusal, or answers that left a choice unresolved; null otherwise. */
  notice: string | null;
  /** A Pull's comparison states; null for a Move Base. */
  comparison: SharingComparison | null;
  /** A Move Base's carried contribution; empty for a Pull. */
  carried: SharingUnitRef[];
  /** Each of `plan.sources`, by its checkpoint and collaborator name. */
  sides?: SharingSide[];
  plan: SharingPlan;
  choices: SharingChoice[];
  /** Explicit answers retained by resolution, including temporarily hidden choices. */
  answers: Record<string, string>;
  unresolved: string[];
  running_agents: SharingRunningAgents;
  /** The checkpoint's database was read though it does not hash to the value
   *  its manifest names; its apply asks the user first. */
  database_modified: boolean;
  /** The warning's text where `database_modified`; null otherwise. */
  database_warning: string | null;
  /** Each other checkpoint the preview read — its base, the checkpoints its
   *  comparison names — whose database was changed outside OpenPhysics; no
   *  apply asks about them. */
  modified_checkpoints: Array<{ checkpoint_id: string; warning: string }>;
}

/** The no-op answer: an ordinary repeat Pull, which writes nothing. */
export interface SharingNoop {
  ok: true;
  noop: true;
}

/** `POST …/pull/preview` and `…/move-base/preview`. */
export type SharingPreviewResponse = ({ ok: true } & SharingPreview) | SharingNoop | SharingRefusal;

/** `POST …/pull/discard` and `…/move-base/discard`: whether the daemon held the
 *  preview it dropped. */
export type SharingDiscardResponse =
  | { ok: true; origin_id: string; preview_id: string; discarded: boolean }
  | SharingRefusal;

export interface SharingApplied {
  ok: true;
  applied: true;
  origin_id: string;
  checkpoint_id: string;
  draft: SharingDraft;
  /** One entry naming the placements a committed install could not make. */
  warnings: SharingError[];
}

/** `POST …/pull` and `…/move-base`. A refusal whose preview's inputs moved, or
 *  whose answers left a choice unresolved, carries the preview to apply next
 *  under a fresh `preview_id`: refreshed, or resolved under the answers given
 *  with each choice they raised. A refusal marked `database_modified` asks
 *  whether to load a checkpoint whose database was changed outside
 *  OpenPhysics: its message is the warning, the preview stays held, and the
 *  same request with `load_modified` installs it. */
export type SharingApplyResponse =
  | SharingApplied
  | SharingNoop
  | (SharingRefusal & { preview?: SharingPreview; database_modified?: boolean });

/** A Push attempt as a refused Push confirmation carries it. */
export interface SharingPushAttempt {
  attempt_id: string;
  checkpoint_id: string;
  state: string;
  detail: string | null;
}

/** What a previewed Push's database holds: the units of its unit families,
 *  the settings families' among them; the files of its file families; and its
 *  directory units. */
export interface SharingPushCounts {
  units: number;
  files: number;
  directories: number;
}

/** `POST …/push/preview`: the `previewed` attempt. */
export interface SharingPushPreview {
  ok: true;
  attempt_id: string;
  origin_id: string;
  checkpoint_id: string;
  state: "previewed";
  scope: SharingScopeKey[];
  manifest: SharingManifest;
  counts: SharingPushCounts;
}

export type SharingPushPreviewResponse = SharingPushPreview | SharingRefusal;

export interface SharingPushed {
  ok: true;
  attempt_id: string;
  origin_id: string;
  checkpoint_id: string;
  state: "recorded";
  /** The local origin folder the checkpoint was published into. */
  folder: string;
  /** Delivery beyond that folder, which no folder origin reports. */
  transport: null;
  draft: SharingDraft;
}

/** `POST …/push`. A refusal carries its attempt, abandoned or kept for a retry. */
export type SharingPushResponse =
  | SharingPushed
  | (SharingRefusal & { attempt?: SharingPushAttempt | null });

/** `POST /sharing/restore-workspace`. A refusal marked `database_modified`
 *  asks as an apply's does. */
export type SharingRestoreResponse =
  | {
      ok: true;
      origin: SharingOrigin;
      draft: SharingDraft;
      restored: SharingDraft[];
      warnings: SharingError[];
    }
  | (SharingRefusal & { database_modified?: boolean });

/** A stage a sharing operation reports as it runs; each value names one stage
 *  of the work. */
export type SharingProgressStage =
  | "capturing"
  | "building"
  | "confirming"
  | "writing_objects"
  | "verifying"
  | "writing_checkpoint"
  | "recording"
  | "materializing"
  | "comparing"
  | "planning"
  | "staging"
  | "committing"
  | "finishing";

/** The operation a progress snapshot is of. */
export type SharingProgressOperation =
  | "push_preview"
  | "push"
  | "pull_preview"
  | "pull"
  | "move_base_preview"
  | "move_base"
  | "diff"
  | "restore"
  | "recovery";

/** `GET /sharing/origins/{origin_id}/progress`: the operation of the origin
 *  the daemon is running, as it last reported it. `done` of `total` is the
 *  stage's counter where it has one; `detail` names the checkpoint being
 *  materialized; `client_request_id` is the one the operation's request
 *  carried. `{active: false}` between operations. */
export interface SharingProgress {
  active: boolean;
  operation?: SharingProgressOperation;
  stage?: SharingProgressStage;
  done?: number;
  total?: number;
  detail?: string;
  client_request_id?: string;
}
