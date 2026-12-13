// Display labels and an option-tag helper for the controlled vocabularies whose
// members are generated in ./generated/vocab. Option VALUES single-source from
// the registry (the *_MEMBERS arrays); the labels here are bespoke UI text kept
// exhaustive against the union types, so adding a member fails the build until a
// label is supplied.

import type { Provider, TargetState, TargetType } from "./generated/vocab";
import type { ProviderCapabilitiesResponse, StaffMember } from "./types";

// Hover copy for the target board: the Active column caption and checkboxes,
// and the state/type pills. Exhaustive against the vocab unions like the label
// maps below, so a new member fails the build until its hover is supplied.
// "Active" is the agents' own vocabulary (an agent will say "activate the
// target"), so the hovers keep the word rather than paraphrasing it away.
export const TARGET_ACTIVE_HOVER =
  "Active targets are the ones the orchestrator will execute. " +
  "Check a target to activate it.";

export const TARGET_STATE_HOVERS: Record<TargetState, string> = {
  draft: "A proposal awaiting your acceptance — accept it to make it dispatchable.",
  ready: "Accepted. If active, the orchestrator queues it at the next dispatch.",
  queued: "The orchestrator has queued the target.",
  inflight: "The target has entered its work loop.",
  blocked: "The last run ended on a blocker — resume it once the blocker is answered.",
  completed: "Marked completed. Completed targets leave the active set.",
};

// The state pill of an in-flight target with no dispatch in motion whose loop's
// closing report came back incomplete: it reads this label, with this hover, in
// place of "inflight".
// The target card's pill where the latest report came back incomplete
export const TARGET_INCOMPLETE_REPORT_LABEL = "incomplete report";

// The hover of the target card's incomplete-report pill
export const TARGET_INCOMPLETE_REPORT_HOVER =
  "The latest report left some items unchecked, and no agent is working on this target now. " +
  "A further round can take it up, or you can mark the target completed as it stands.";

export const TARGET_TYPE_HOVERS: Record<TargetType, string> = {
  essential: "A deliverable the project needs — core scope.",
  stretch: "A nice-to-have beyond the core scope.",
};

export const PROVIDER_LABELS: Record<Provider, string> = {
  codex: "Codex",
  claude_code: "Claude Code",
  opencode: "OpenCode",
};

// The character a human types before a skill name to invoke it in a given
// harness (Claude Code `/`, Codex `$`). Mirrors the Python adapter layer
// (`ProviderAdapter.skill_command_prefix`). Agent-facing content names skills
// bare (the agent localizes); only human-facing UI renders this prefix. An
// unknown/absent provider yields no prefix (the bare name). This table is the
// fallback: the daemon serves the active provider's own prefix, which follows
// the installed version.
export const SKILL_COMMAND_PREFIX: Record<Provider, string> = {
  codex: "$",
  claude_code: "/",
  // OpenCode 2 attaches a skill to the prompt as an `@openphysics-<stem>`
  // mention; OpenCode 1 registers it as the slash command `/openphysics-<stem>`.
  // Without a served prefix the OpenCode 2 form is assumed.
  opencode: "@",
};

/** The prefix for `provider`: the daemon's served
 *  `capabilities.skill_command_prefix` when it is non-empty and the served
 *  provider is the one being rendered, else the fallback table. An older daemon
 *  serves no prefix, and a provider other than the active one (a wizard draft
 *  choosing a different harness) has no served value of its own. */
export function skillCommandPrefix(
  provider: string | null | undefined,
  served?: Pick<ProviderCapabilitiesResponse, "provider" | "capabilities"> | null,
): string {
  const servedPrefix = served?.capabilities?.skill_command_prefix;
  if (
    provider
    && served?.provider === provider
    && typeof servedPrefix === "string"
    && servedPrefix !== ""
  ) {
    return servedPrefix;
  }
  return (provider && SKILL_COMMAND_PREFIX[provider as Provider]) || "";
}

// Assistant/Orchestrator staffing shape. Not a registry vocab: it is a Step-1
// wizard *preference* (and a dashboard/settings control) that the daemon
// translates into a main-staff rewrite via POST /settings/assistant-orchestrator.
// The members/labels are hand-authored here, mirroring the backend's
// ASSISTANT_ORCHESTRATOR_VALUES (openphysics.wizard).
export type AssistantOrchestrator = "split" | "joint";

export const ASSISTANT_ORCHESTRATOR_MEMBERS = ["split", "joint"] as const;

export const ASSISTANT_ORCHESTRATOR_DEFAULT: AssistantOrchestrator = "joint";

export const ASSISTANT_ORCHESTRATOR_LABELS: Record<AssistantOrchestrator, string> = {
  split: "Split (parallel Assistant and Orchestrator threads; most efficient)",
  joint: "Joint (single chat thread; simplest to use, default)",
};

// The two main-thread roles. AO is "split" when each is its own single-role main
// member, "joint" when one main member wears both, "custom" otherwise.
const MAIN_ROLES = ["assistant", "orchestrator"] as const;

/**
 * The derived split/joint/custom shape read off the live staff list — the
 * client-side mirror of ``service.assistant_orchestrator_shape``. Keep the two
 * rules in lockstep. ``custom`` = an extra (non-AO) role on a main member, only
 * some of the AO roles staffed, or an unusual distribution.
 */
export function deriveAssistantOrchestratorShape(
  staff: readonly StaffMember[] | undefined,
): AssistantOrchestrator | "custom" {
  const mains = (staff ?? []).filter((m) => m && m.slot === "main");
  const roleLists = mains.map((m) => m.roles ?? []);
  const flat = roleLists.flat();
  const wanted = [...MAIN_ROLES].sort();
  if (flat.some((role) => !(MAIN_ROLES as readonly string[]).includes(role))) {
    return "custom";
  }
  if (JSON.stringify([...flat].sort()) !== JSON.stringify(wanted)) {
    return "custom";
  }
  if (mains.length === 1) {
    return "joint";
  }
  if (roleLists.every((roles) => roles.length === 1)) {
    return "split";
  }
  return "custom";
}

/**
 * Render `<option>` tags for `members`, using `labels[member]` when provided.
 * Pass `selected` to mark one option pre-selected, so the default does not
 * depend on member order.
 */
export function optionTags(
  members: readonly string[],
  labels?: Readonly<Record<string, string>>,
  selected?: string,
): string {
  return members
    .map((member) => {
      const label = labels && labels[member] ? labels[member] : member;
      const mark = member === selected ? " selected" : "";
      return `<option value="${member}"${mark}>${label}</option>`;
    })
    .join("\n");
}
