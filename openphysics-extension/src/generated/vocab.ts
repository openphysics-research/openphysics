// Generated from openphysics/vocab.py. Do not edit by hand.
// Regenerate: python -P -m openphysics.vocab_codegen


export type Verdict = "FATAL" | "SERIOUS" | "WARNING" | "MINOR" | "NOISSUE";
export const VERDICT_MEMBERS = ["FATAL", "SERIOUS", "WARNING", "MINOR", "NOISSUE"] as const;
export const VERDICT_DEFAULT: Verdict = "WARNING";

export type NodeStatus = "prenode" | "provisional" | "verified" | "locked";
export const NODE_STATUS_MEMBERS = ["prenode", "provisional", "verified", "locked"] as const;

export type ReviewState = "unreviewed" | "local_verified";
export const REVIEW_STATE_MEMBERS = ["unreviewed", "local_verified"] as const;
export const REVIEW_STATE_DEFAULT: ReviewState = "unreviewed";

export type DraftResolution = "open" | "resolved" | "abandoned";
export const DRAFT_RESOLUTION_MEMBERS = ["open", "resolved", "abandoned"] as const;
export const DRAFT_RESOLUTION_DEFAULT: DraftResolution = "open";

export type NodeVariableRole = "introduced" | "used";
export const NODE_VARIABLE_ROLE_MEMBERS = ["introduced", "used"] as const;

export type FlagSource = "direct" | "inherited";
export const FLAG_SOURCE_MEMBERS = ["direct", "inherited"] as const;

export type Actor = "agent" | "human" | "system";
export const ACTOR_MEMBERS = ["agent", "human", "system"] as const;

export type AttributionConfidence = "certain" | "probable" | "ambiguous" | "unattributed";
export const ATTRIBUTION_CONFIDENCE_MEMBERS = ["certain", "probable", "ambiguous", "unattributed"] as const;
export const ATTRIBUTION_CONFIDENCE_DEFAULT: AttributionConfidence = "unattributed";

export type TargetKind = "node" | "target" | "paper" | "config";
export const TARGET_KIND_MEMBERS = ["node", "target", "paper", "config"] as const;
export const TARGET_KIND_DEFAULT: TargetKind = "node";

export type TargetState = "draft" | "ready" | "queued" | "inflight" | "blocked" | "completed";
export const TARGET_STATE_MEMBERS = ["draft", "ready", "queued", "inflight", "blocked", "completed"] as const;

export type TargetType = "essential" | "stretch";
export const TARGET_TYPE_MEMBERS = ["essential", "stretch"] as const;
export const TARGET_TYPE_DEFAULT: TargetType = "essential";

export type Provider = "claude_code" | "codex" | "opencode";
export const PROVIDER_MEMBERS = ["claude_code", "codex", "opencode"] as const;
export const PROVIDER_DEFAULT: Provider = "claude_code";

export type KnowledgeSourceStrictness = "graph-only" | "graph-or-papers" | "graph-papers-or-llm";
export const KNOWLEDGE_SOURCE_STRICTNESS_MEMBERS = ["graph-only", "graph-or-papers", "graph-papers-or-llm"] as const;
export const KNOWLEDGE_SOURCE_STRICTNESS_DEFAULT: KnowledgeSourceStrictness = "graph-or-papers";

export type CommunicationsKind = "brief" | "report" | "relay";
export const COMMUNICATIONS_KIND_MEMBERS = ["brief", "report", "relay"] as const;

export type SessionKind = "main" | "subagent" | "unknown";
export const SESSION_KIND_MEMBERS = ["main", "subagent", "unknown"] as const;
export const SESSION_KIND_DEFAULT: SessionKind = "unknown";

export type ArtifactKind = "file" | "prenode" | "judgment";
export const ARTIFACT_KIND_MEMBERS = ["file", "prenode", "judgment"] as const;

export type ProductKind = "prenode" | "file" | "directory" | "target_completion";
export const PRODUCT_KIND_MEMBERS = ["prenode", "file", "directory", "target_completion"] as const;
export const PRODUCT_KIND_DEFAULT: ProductKind = "prenode";

export type ProjectStateSource = "config" | "wizard" | "dashboard" | "system" | "importer" | "extension";
export const PROJECT_STATE_SOURCE_MEMBERS = ["config", "wizard", "dashboard", "system", "importer", "extension"] as const;

export type ReadinessStatus = "ready" | "warning" | "unknown" | "blocking";
export const READINESS_STATUS_MEMBERS = ["ready", "warning", "unknown", "blocking"] as const;

export type ReadinessSeverity = "info" | "warning" | "error";
export const READINESS_SEVERITY_MEMBERS = ["info", "warning", "error"] as const;
