/**
 * Dashboard pure logic.
 *
 * The dashboard webview is mostly rendering; the decisions worth testing live
 * here, vscode-free, so they are unit-checkable and the inline webview script
 * stays thin. Three surfaces draw on this module:
 *
 *  - **Attention inbox:** tier metadata, the per-type icon and action choice, the
 *    detail-body rendering, and the two client-injected items the daemon cannot
 *    serve — its own absence, and a frontend/backend version mismatch (the stale
 *    component is the one that would have to report it).
 *  - **Activity pulse:** the change-row → one-line projection, the
 *    category taxonomy (derived from `change_log` operations), the coarse-actor /
 *    attribution-confidence cues, and the ephemeral category-visibility predicate.
 *  - **Targets board:** the user-ordering merge/move (persisted dashboard-side,
 *    human-exclusive like `active`), advisory dependency resolution, and the
 *    confirm-done → Done-section derivation (a completed target is "signed off"
 *    once its inbox gate is acked, i.e. no longer in the live attention list).
 */

import type {
  AttentionItem,
  ChangeRow,
  JudgmentRunItem,
  TargetDeleteRemovals,
  TargetRow,
} from "./types";
import type { SharingFocus } from "./sharingModel";
import { humanizeLabel } from "./labels";
import { VERDICT_MEMBERS } from "./generated/vocab";

// ---- Attention inbox ------------------------------------------------------

export interface TierMeta {
  label: string;
  icon: string;
  /** A CSS colour expression (VS Code theme var) for the row's left accent. */
  accent: string;
}

/** Severity ladder (spec "The attention inbox"): 1 broken → 4 FYI. */
export const TIER_META: Record<number, TierMeta> = {
  1: { label: "Needs attention", icon: "⛔", accent: "var(--vscode-editorError-foreground)" },
  2: { label: "Needs review", icon: "✋", accent: "var(--vscode-editorWarning-foreground)" },
  3: { label: "Flagged", icon: "⚑", accent: "var(--vscode-charts-purple, var(--vscode-editorWarning-foreground))" },
  4: { label: "FYI", icon: "ℹ", accent: "var(--vscode-descriptionForeground)" },
};

export function tierMeta(tier: number): TierMeta {
  return TIER_META[tier] || TIER_META[4];
}

/** Stable id of the one item the frontend injects itself (heartbeat loss). */
export const DAEMON_DOWN_ITEM_ID = "daemon:down";

/**
 * The structural exception to "the daemon serves the full list": the daemon
 * cannot report its own death, so on heartbeat loss the frontend injects this
 * synthetic tier-1 item. On respawn the recompute-from-disk drops it.
 */
export function syntheticDaemonDownItem(): AttentionItem {
  return {
    id: DAEMON_DOWN_ITEM_ID,
    tier: 1,
    type: "daemon_down",
    title: "The OpenPhysics engine isn't responding",
    deep_link: { kind: "none" },
    created_at: null,
    meta: {},
    ackable: false,
  };
}

/**
 * The served list with the daemon-absence item folded in when disconnected.
 * Tier-1 sorts first, so it is prepended; when connected the served list is
 * returned untouched (it is already tier-sorted by the daemon).
 */
export function withDaemonPresence(items: AttentionItem[], connected: boolean): AttentionItem[] {
  if (connected) {
    return items;
  }
  return [syntheticDaemonDownItem(), ...items];
}

/** Stable id of the standing frontend/backend version-mismatch item. */
export const VERSION_MISMATCH_ITEM_ID = "backend:version-mismatch";

/**
 * The version facts the mismatch item is derived from — the backend-setup
 * `DetectResult` narrowed to what the row states, so this module stays free of
 * the bootstrap layer's node dependencies. `installedVersion` is the backend
 * provisioned on this machine; `bundledVersion` is the one this extension ships.
 */
export interface BackendVersionState {
  status: string;
  installedVersion?: string;
  bundledVersion?: string;
}

/**
 * The second item the daemon cannot serve: when the two halves disagree about
 * their version, the stale component is exactly the one that would have to
 * derive the row. So the frontend composes it from `detect()` and stands it up
 * for as long as the mismatch holds — no ack, no one-shot push; it disappears
 * when the versions agree.
 *
 * `update` (backend behind the extension) and `downgrade` (backend ahead of it)
 * are the same mismatch seen from either side; both resolve through
 * `openphysics.setupBackend`, which prompts for the matching direction.
 */
export function syntheticVersionMismatchItem(
  state: BackendVersionState | undefined
): AttentionItem | null {
  const installed = state?.installedVersion;
  const bundled = state?.bundledVersion;
  if (!installed || !bundled) {
    return null;
  }
  if (state.status !== "update" && state.status !== "downgrade") {
    return null;
  }
  const ahead = state.status === "downgrade";
  return {
    id: VERSION_MISMATCH_ITEM_ID,
    tier: 2,
    type: "version_mismatch",
    title: ahead
      ? `The OpenPhysics engine is newer than this extension: backend ${installed}, extension ${bundled}`
      : `The OpenPhysics engine is out of date: backend ${installed}, extension ${bundled}`,
    body: ahead
      ? "Downgrade the backend to match this extension."
      : "Until you upgrade, this project keeps running on the older backend. OpenPhysics may not work as intended when version numbers mismatch.",
    deep_link: { kind: "none" },
    created_at: null,
    meta: { direction: ahead ? "ahead" : "behind", installed_version: installed, bundled_version: bundled },
    ackable: false,
  };
}

/**
 * The served list with the version-mismatch item folded in while the two halves
 * disagree. Tier-2, so it is prepended ahead of the served rows; agreeing
 * versions return the served list untouched.
 */
export function withVersionMismatch(
  items: AttentionItem[],
  state: BackendVersionState | undefined
): AttentionItem[] {
  const item = syntheticVersionMismatchItem(state);
  return item ? [item, ...items] : items;
}

/** Stable id of the release-notes nudge the frontend composes after an upgrade. */
export const RELEASE_NOTES_ITEM_ID = "backend:release-notes";

/**
 * The installed version whose release notes the user has not read: the
 * backend is healthy (so the installed version is the one this extension's
 * notes describe) and differs from the version last recorded as seen. Read or
 * dismissed, the version is recorded and the answer is undefined until the
 * next upgrade lands. `seen` is per user, not per project, so one dismissal
 * covers every workspace.
 */
export function unseenReleaseVersion(
  state: BackendVersionState | undefined,
  seen: string | undefined
): string | undefined {
  if (!state || state.status !== "healthy" || !state.installedVersion) {
    return undefined;
  }
  return state.installedVersion === seen ? undefined : state.installedVersion;
}

/**
 * The third frontend-composed item: a landed upgrade has notes to read, and
 * only the extension knows whether this user has read them. Tier-4 (FYI),
 * ackable — the ✕ records the version as seen without touching the daemon's
 * ack-set, which knows nothing of this row.
 */
export function syntheticReleaseNotesItem(version: string): AttentionItem {
  return {
    id: RELEASE_NOTES_ITEM_ID,
    tier: 4,
    type: "release_notes",
    title: `OpenPhysics ${version} is installed. See what's new.`,
    body: "Read the release notes for this version, or dismiss to hide this until the next update.",
    deep_link: { kind: "none" },
    created_at: null,
    meta: { version },
    ackable: true,
  };
}

/** The list with the release-notes row appended while a version is unseen. */
export function withReleaseNotes(
  items: AttentionItem[],
  unseenVersion: string | undefined
): AttentionItem[] {
  return unseenVersion ? [...items, syntheticReleaseNotesItem(unseenVersion)] : items;
}

export type AttentionActionKind =
  | "confirm"
  | "navigate"
  | "upgrade"
  | "release_notes"
  | "recheck"
  | "none";

/**
 * The row's type icon (spec row model: tier accent · type icon · summary · one
 * action). Severity already reads from the tier divider + accent bar, so the
 * icon says *what kind of thing* needs attention, in the same glyph vocabulary
 * as the pulse category bar (◎ targets · ⚑ flags · ✎ guidance). Text-presentation
 * glyphs only — no emoji, so rows render monochrome on every platform.
 */
export function attentionTypeIcon(type: string): string {
  switch (type) {
    case "daemon_down":
      return "⊘";
    case "stale_main_bundle":
    case "version_mismatch":
      // Both rows say "stale — refresh the component that fell behind".
      return "↻";
    case "release_notes":
      // Something new landed.
      return "✦";
    case "target_draft":
    case "target_blocked":
    case "target_completed":
    case "loop_dispatch":
      return "◎";
    case "flag":
      return "⚑";
    case "lesson":
      return "✎";
    case "readiness_blocking":
      return "⊘";
    case "config_agent_applied":
      // Settings, in the pulse bar's System glyph.
      return "⚙";
    default:
      return "ℹ";
  }
}

/** The primary affordance verb + what activating it does, per item type. */
export function attentionPrimaryAction(item: AttentionItem): { label: string; kind: AttentionActionKind } {
  switch (item.type) {
    case "daemon_down":
      return { label: "", kind: "none" };
    case "version_mismatch":
      // Runs `openphysics.setupBackend`, which prompts to update or to reinstall
      // depending on which half is ahead; the verb names the direction the user
      // is about to consent to.
      return {
        label: item.meta?.direction === "ahead" ? "Downgrade" : "Upgrade",
        kind: "upgrade",
      };
    case "release_notes":
      // Opens the shipped release notes in the markdown preview (a host
      // command, not a navigation); reading records the version as seen.
      return { label: "Read", kind: "release_notes" };
    case "first_run":
      // Onboarding nudge: the title carries the openphysics-… skill reminder and
      // the help pointer, and the action happens in the agent chat — so there is no
      // in-webview navigation, only the dismiss ✕ (it is ackable).
      return { label: "", kind: "none" };
    case "stale_main_bundle":
      // A live main thread is running a since-recomposed role file. The fix is a
      // /clear in the agent chat (outside the webview), so no navigation; the row
      // expands to reveal the instructions in its body. Not ackable — it
      // auto-clears when the thread restarts.
      return { label: "", kind: "none" };
    case "target_completed":
      return { label: "Confirm ✓", kind: "confirm" };
    case "target_draft":
      return { label: "Review", kind: "navigate" };
    case "target_pending_edit":
      // A staged agent edit: the accept/reject buttons live on the target card,
      // so this navigates. Without an explicit case it fell through to the
      // default "Open", which reads as an FYI on a row that gates a write.
      return { label: "Review", kind: "navigate" };
    case "config_pending_edit":
      // Accept and Reject settle this row's setting. Review opens its setting
      // on the Project page or in Settings.
      return { label: "Review", kind: "navigate" };
    case "config_agent_applied":
      // A digest of config an agent already applied. Nothing is pending, so the
      // action is a look at what changed; the ✕ acks the digest away.
      return { label: "Review", kind: "navigate" };
    case "target_blocked":
      return { label: "Resolve", kind: "navigate" };
    case "flag":
      return { label: "Resolve", kind: "navigate" };
    case "lesson":
      return { label: "Integrate", kind: "navigate" };
    case "codex_hook_not_firing":
      // The remedy is a write only the harness can make, in its own settings, so
      // what this row can offer is to look again. The verdict reads a file the
      // harness owns: "I have approved them" is a question, not a navigation.
      return { label: "Recheck", kind: "recheck" };
    case "readiness_blocking":
      // A blocked provider/capability precondition. "Open" (the default) reads as
      // an FYI on a tier-1 row; the user needs to know something must be repaired.
      return { label: "Resolve", kind: "navigate" };
    default:
      return { label: "Open", kind: "navigate" };
  }
}

/**
 * Whether the row offers Accept and Reject for its proposed setting.
 */
export function attentionInlineResolve(item: AttentionItem): boolean {
  return item.type === "config_pending_edit";
}

// ---- inbox body segmentation ----------------------------------------------

export interface InboxBodySegment {
  text: string;
  /** A `$skill-name` invocation the user types in the agent chat. */
  token: boolean;
}

/**
 * Split a body into its plain runs and the skill invocations between them
 * (`$openphysics-assistant`). Every shipped skill token carries the product
 * prefix, and requiring it keeps inline TeX in a physics body (`$K_3$`) out
 * of the chips; the token then runs over alphanumerics, hyphens, and
 * underscores, so it ends before the punctuation that follows in a sentence.
 */
export function skillTokenSegments(body: string | null | undefined): InboxBodySegment[] {
  const text = body == null ? "" : String(body);
  const pattern = /\$openphysics[A-Za-z0-9_-]*/g;
  const segments: InboxBodySegment[] = [];
  let last = 0;
  for (let match = pattern.exec(text); match; match = pattern.exec(text)) {
    if (match.index > last) {
      segments.push({ text: text.slice(last, match.index), token: false });
    }
    segments.push({ text: match[0], token: true });
    last = match.index + match[0].length;
  }
  if (last < text.length) {
    segments.push({ text: text.slice(last), token: false });
  }
  return segments;
}


/**
 * Where a `kind:"readiness"` inbox item resolves. The kind covers two unrelated
 * families: the attribution collisions (`hook_approval` — an attribution hook
 * that is registered but not firing, and the id-less brief overlap it causes) resolve on
 * the attribution panel, while a blocking provider check opens the Settings
 * panel's Readiness group on that check, where its remedy and its setup action
 * stand. Routing on the kind alone sends half of them to the wrong screen.
 *
 * Pure so the choice is unit-testable — the webview's `followLink` is an inline
 * string and the mapper is a private method, so neither is reachable from a test.
 */
export function readinessLinkDestination(
  itemType: string,
  checkId: string | undefined
): "attribution" | "readiness-list" {
  // The collision item and the firing blocker share the kind and both check
  // ids, and resolve on the attribution panel: releasing a stale task claim
  // and asserting serial dispatch both live there. The blocker's own remedy —
  // the approval, written in the harness's settings — is outside the editor,
  // so its primary action is a recheck (attentionPrimaryAction).
  return checkId && checkId !== "hook_approval" && checkId !== "hook_trust"
    ? "readiness-list"
    : "attribution";
}


/**
 * Where a `kind:"sharing"` inbox item opens: the sharing panel on the origin its
 * link carries, with the checkpoints an arrival item lists (`meta.checkpoints`,
 * oldest first) marked in that origin's history. Undefined for any other link,
 * or one that names no origin.
 *
 * Pure so the routing is unit-testable, as `readinessLinkDestination` is.
 */
export function sharingLinkFocus(
  item: Pick<AttentionItem, "deep_link" | "meta">
): SharingFocus | undefined {
  const link = item.deep_link;
  if (link?.kind !== "sharing" || typeof link.origin_id !== "string" || !link.origin_id) {
    return undefined;
  }
  const listed = Array.isArray(item.meta?.checkpoints) ? (item.meta.checkpoints as unknown[]) : [];
  const checkpoints = listed
    .map((entry) =>
      entry && typeof entry === "object" ? (entry as { checkpoint_id?: unknown }).checkpoint_id : undefined
    )
    .filter((id): id is string => typeof id === "string" && id.length > 0);
  return { originId: link.origin_id, checkpoints };
}


/** The highest-severity (lowest-number) tier present — the badge tier. */
export function badgeTier(items: Array<{ tier: number }>): number | null {
  return items.reduce<number | null>(
    (lowest, item) => (lowest === null || item.tier < lowest ? item.tier : lowest),
    null
  );
}

// ---- Activity pulse -------------------------------------------------------

export interface PulseCategory {
  id: string;
  label: string;
  icon: string;
}

/**
 * The pulse's category taxonomy (spec "Activity pulse" / open-question resolved
 * here): the coarse groups the ephemeral icon-bar toggles and the persistent
 * per-type popover are organised by. Every `change_log` row maps to exactly one
 * via {@link changeCategory}; unknown operations fall to System so nothing is
 * silently dropped.
 */
export const PULSE_CATEGORIES: PulseCategory[] = [
  { id: "nodes", label: "Nodes", icon: "◆" },
  { id: "flags", label: "Flags", icon: "⚑" },
  // The judgments' category in the Activity feed and the Activity Log, its label and glyph
  { id: "judgments", label: "Judgments", icon: "⚖" },
  { id: "targets", label: "Targets", icon: "◎" },
  { id: "annotations", label: "Annotations", icon: "✎" },
  { id: "literature", label: "Literature", icon: "❡" },
  { id: "system", label: "System", icon: "⚙" },
];

const FLAG_OPS = new Set(["flag", "unflag", "flag_cascade", "unflag_cascade"]);
/** The judgment rows, and the pulse's entry that folds them, whatever they judged. */
const JUDGMENT_OPS = new Set([
  "judge_node",
  "judge_prenode",
  "judge_file",
  "judge_target_completion",
  "judgment_run",
]);
const ANNOTATION_OPS = new Set(["annotate"]);

export interface PulseTypeGroup {
  category: string;
  label: string;
  ops: Array<{ op: string; label: string }>;
}

/**
 * The full pulse type taxonomy (spec "Activity pulse" / the 3c open question,
 * resolved here): every category and the finer operation buckets it can carry.
 * The persistent filter popover renders this in its entirety — independent of
 * what has appeared in the feed yet — so the user toggles against the whole
 * vocabulary, not just the rows currently on screen. A row's filter key is
 * `category:bucket` ({@link pulseRowKey}); filtering is client-side over the
 * recent window, so a category and its bucketed op never collide across kinds
 * (`nodes:create` vs `targets:create` are distinct keys).
 */
export const PULSE_TAXONOMY: PulseTypeGroup[] = [
  {
    category: "nodes",
    label: "Nodes",
    ops: [
      { op: "create", label: "created" },
      { op: "update", label: "updated" },
      { op: "rename", label: "renamed" },
      { op: "verify", label: "verified" },
      { op: "lock", label: "locked" },
      { op: "unlock", label: "unlocked" },
      { op: "delete", label: "deleted" },
      { op: "other", label: "other" },
    ],
  },
  {
    category: "flags",
    label: "Flags",
    ops: [
      { op: "flag", label: "raised" },
      { op: "unflag", label: "cleared" },
    ],
  },
  {
    category: "judgments",
    label: "Judgments",
    // The judgments' one type in the feed's filter
    ops: [{ op: "judge", label: "judged" }],
  },
  {
    category: "targets",
    label: "Targets",
    ops: [
      { op: "create", label: "created" },
      { op: "propose", label: "proposed" },
      { op: "update", label: "updated" },
      { op: "transition", label: "lifecycle" },
      { op: "delete", label: "deleted" },
      { op: "other", label: "other" },
    ],
  },
  {
    category: "annotations",
    label: "Annotations",
    ops: [
      { op: "annotate", label: "annotated" },
      { op: "other", label: "other" },
    ],
  },
  {
    category: "literature",
    label: "Literature",
    ops: [
      { op: "create", label: "added" },
      { op: "update", label: "updated" },
      { op: "other", label: "other" },
    ],
  },
  {
    category: "system",
    label: "System",
    ops: [{ op: "other", label: "events" }],
  },
];

/** The bucketed operation a change row filters under within its category. */
export function pulseDisplayOp(row: Pick<ChangeRow, "operation" | "field" | "target_kind">): string {
  if (JUDGMENT_OPS.has(row.operation || "")) {
    return "judge";
  }
  if (row.field === "state") {
    return "transition";
  }
  const op = row.operation || "";
  if (op === "flag" || op === "unflag" || op === "annotate" || op === "propose") {
    return op;
  }
  if (op === "flag_cascade") {
    return "flag";
  }
  if (op === "unflag_cascade") {
    return "unflag";
  }
  if (op === "verify" || op === "verified" || op === "review_pass") {
    return "verify";
  }
  if (["create", "update", "rename", "delete", "lock", "unlock"].includes(op)) {
    return op;
  }
  return "other";
}

/** The `category:bucket` filter key a row matches against the persistent set. */
export function pulseRowKey(row: Pick<ChangeRow, "operation" | "field" | "target_kind">): string {
  return `${changeCategory(row)}:${pulseDisplayOp(row)}`;
}

/** Map a change row to its pulse category (by operation, then target_kind). */
export function changeCategory(row: Pick<ChangeRow, "operation" | "target_kind">): string {
  const op = row.operation || "";
  if (JUDGMENT_OPS.has(op)) {
    return "judgments";
  }
  if (FLAG_OPS.has(op)) {
    return "flags";
  }
  if (ANNOTATION_OPS.has(op) || op.startsWith("annotation")) {
    return "annotations";
  }
  switch (row.target_kind) {
    case "target":
      return "targets";
    case "paper":
      return "literature";
    case "node":
      return "nodes";
    default:
      return "system";
  }
}

/** Collapse the change actor to the three coarse buckets the pulse filters on. */
export function coarseActor(actor: string | null | undefined): "human" | "agent" | "system" {
  if (actor === "human" || actor === "agent") {
    return actor;
  }
  return "system";
}

/**
 * The refine-on-arrival confidence cue: a row renders coarse immediately and
 * sharpens in place as attribution climbs `unattributed → probable → certain`.
 * `cue` is a glyph beside the actor; empty once certain.
 */
export function attributionCue(status: string | null | undefined): { cue: string; title: string } {
  switch (status) {
    case "certain":
      return { cue: "", title: "attribution confirmed" };
    case "probable":
      return { cue: "~", title: "probable attribution" };
    case "ambiguous":
      return { cue: "?", title: "ambiguous attribution" };
    default:
      return { cue: "…", title: "not yet attributed" };
  }
}

const SNAPSHOT_FALLBACK = "(item)";

function changeLabel(row: ChangeRow): string {
  return (
    row.target_label_snapshot ||
    humanizeLabel(row.node_label_snapshot) ||
    row.target_id ||
    (row.node_id !== null && row.node_id !== undefined ? `node ${row.node_id}` : SNAPSHOT_FALLBACK)
  );
}

/** Adjacent config autosaves within this gap fold into one pulse row. */
export const CONFIG_RUN_MAX_GAP_MS = 15 * 60 * 1000;

/**
 * Collapse runs of config autosave rows for display — the log itself stays
 * append-only, one row per autosave. A run is a maximal set of *adjacent*
 * rows (the served list is log-ordered, newest first) with `target_kind:
 * "config"`, the same path (`target_id`), operation, and actor, each within
 * `CONFIG_RUN_MAX_GAP_MS` of the next. The survivor is the newest row —
 * its id keys the list and its `new_value` is the value that stands — with
 * the run's oldest `old_value` (the value before the edit began),
 * `config_run_count`, and `config_run_started_at`. Any other row in between,
 * a different path, or a different actor starts a fresh run, so nothing that
 * happened between two edits is ever folded over.
 */
export function collapseConfigAutosaveRuns(rows: ChangeRow[]): ChangeRow[] {
  const out: ChangeRow[] = [];
  let index = 0;
  while (index < rows.length) {
    const head = rows[index];
    let end = index;
    if (head.target_kind === "config" && head.target_id) {
      while (end + 1 < rows.length) {
        const next = rows[end + 1];
        if (
          next.target_kind !== "config" ||
          next.target_id !== head.target_id ||
          next.operation !== head.operation ||
          next.actor !== head.actor
        ) {
          break;
        }
        const gap = Date.parse(rows[end].created_at) - Date.parse(next.created_at);
        if (!Number.isFinite(gap) || gap < 0 || gap > CONFIG_RUN_MAX_GAP_MS) break;
        end += 1;
      }
    }
    if (end === index) {
      out.push(head);
    } else {
      const oldest = rows[end];
      out.push({
        ...head,
        old_value: oldest.old_value,
        config_run_count: end - index + 1,
        config_run_started_at: oldest.created_at,
      });
    }
    index = end + 1;
  }
  return out;
}

/**
 * The one-line "what happened" for a pulse row — verb + the affected entity, no
 * diff (the old/new value is a drill-down, never on the row). Lifecycle-edge
 * operations (`field === "state"`) read as a transition arrow. A collapsed
 * config autosave run carries its count: "updated «x» (x) ×6".
 */
export function changeSummary(row: ChangeRow): string {
  const label = changeLabel(row);
  const op = row.operation || "";
  if (row.field === "state" && row.new_value) {
    return `«${label}» → ${row.new_value}`;
  }
  switch (op) {
    case "create":
      return row.target_kind === "target" ? `created target «${label}»` : `created «${label}»`;
    case "propose":
      return `proposed target «${label}»`;
    case "delete":
      return `deleted «${label}»`;
    case "flag":
      return row.new_value ? `flagged «${label}»: ${row.new_value}` : `flagged «${label}»`;
    case "unflag":
      return `cleared flag on «${label}»`;
    case "rename":
      return row.new_value ? `renamed «${label}» → ${row.new_value}` : `renamed «${label}»`;
    case "annotate":
      return `annotated «${label}»`;
    case "lock":
      return `locked «${label}»`;
    case "unlock":
      return `unlocked «${label}»`;
    case "verify":
    case "verified":
      return `verified «${label}»`;
    case "review_pass":
      // The Activity summary of a review pass
      return `review passed on «${label}»`;
    case "unverify":
      return `«${label}» back to provisional`;
    case "backfill_provenance":
      return `recorded provenance for «${label}»`;
    case "adopt_ownership":
      return `recorded loop ownership for «${label}»`;
    case "reflag":
      return row.new_value
        ? `«${label}» still flagged: ${row.new_value}`
        : `«${label}» still flagged`;
    case "flag_cascade": {
      const members = _flagCascadeMembers(row);
      if (members?.cause === "migration") {
        const count = members.stamped.count + members.cleared.count + members.repointed.count;
        return `updated inherited flags on ${count} node${count === 1 ? "" : "s"} during schema migration`;
      }
      return members === null
        ? `changed inherited flags from «${label}»`
        : `assigned inherited flags to ${members.stamped.count}${members.stamped.source("from", label)}`;
    }
    case "unflag_cascade": {
      const members = _flagCascadeMembers(row);
      if (members === null) return `cleared inherited flags from «${label}»`;
      const { cleared, repointed } = members;
      if (repointed.count === 0) {
        return `cleared inherited flags on ${cleared.count}${cleared.source("from", label)}`;
      }
      if (cleared.count === 0) {
        return `changed inherited flag sources on ${repointed.count}${repointed.source("to", label)}`;
      }
      return `cleared inherited flags on ${cleared.count}${cleared.source("from")} and changed sources on ${repointed.count}${repointed.source("to", label)}`;
    }
    case "clear_review_pass":
      return `review pass cleared on «${label}»`;
    case "judge_node":
    case "judge_prenode":
      // The Activity summary of a node's judgment
      return row.new_value ? `judged «${label}»: ${row.new_value}` : `judged «${label}»`;
    case "judge_file":
      // The Activity summary of a file's judgment, with its verdict
      return row.new_value ? `judged file «${label}»: ${row.new_value}` : `judged file «${label}»`;
    case "judge_target_completion":
      // The Activity summary of a target completion's judgment, with its verdict
      return row.new_value
        ? `judged target completion «${label}»: ${row.new_value}`
        : `judged target completion «${label}»`;
    case "curate_review_off":
      // The Activity summary of a curation the gate passed with review off
      return `curated «${label}» with review off`;
    case "curate_review_override":
      // The Activity summary of a curation made over the review gate
      return `curated «${label}» on the user's own judgement`;
    case "readvance_revision":
      // The Activity summary of a draft moved to its loop's later revision
      return row.new_value
        ? `«${label}» moved to revision ${row.new_value}`
        : `«${label}» moved to a new revision`;
    case "update_user_scope":
      // The Activity summary of a setting written for every project
      return `updated «${label}» for all of the user's projects`;
    case "stage_config_edit":
      // The Activity summary of an agent's staged setting change
      return `proposed a change to «${label}»`;
    case "accept_config_edit":
      // The Activity summary of an accepted setting change
      return `accepted the proposed change to «${label}»`;
    case "reject_config_edit":
      // The Activity summary of a rejected setting change
      return `rejected the proposed change to «${label}»`;
    case "propose_edit":
      // The Activity summary of an agent's proposed node edit
      return `proposed an edit to «${label}»`;
    case "accept_edit_proposal":
      // The Activity summary of an accepted node edit proposal
      return `accepted the proposed edit to «${label}»`;
    case "reject_edit_proposal":
      // The Activity summary of a rejected node edit proposal
      return `rejected the proposed edit to «${label}»`;
    case "resolve_draft":
      return row.new_value === "abandoned"
        ? `abandoned draft «${label}»`
        : `resolved draft «${label}»`;
    case "delete_stage":
      // A target delete takes its abandoned Stages with it; the companion row
      // (`draft_resolution_targets`) carries the products those rows recorded.
      return row.field === "draft_resolution_targets"
        ? `removed the product records of «${label}»`
        : `removed Stage «${label}»`;
    case "carry_origin_report":
      return `recorded origin for «${label}»`;
    case "update_annotation":
      return `edited an annotation on «${label}»`;
    case "delete_annotation":
      return `removed an annotation on «${label}»`;
    case "bump_revision":
      return row.new_value
        ? `«${label}» → revision ${row.new_value}`
        : `new revision of «${label}»`;
    case "stage_pending_edit":
      return `staged an edit to «${label}»`;
    case "accept_pending_edit":
      return `accepted the staged edit to «${label}»`;
    case "reject_pending_edit":
      return `rejected the staged edit to «${label}»`;
    case "paper_register":
      return `added paper «${label}»`;
    case "paper_update":
      return `updated paper «${label}»`;
    case "update":
      if (row.updated_fields && row.updated_fields.length > 1) {
        return `updated «${label}» (${row.updated_fields.join(", ")})${_runSuffix(row)}`;
      }
      return (
        (row.field ? `updated «${label}» (${row.field})` : `updated «${label}»`) +
        _runSuffix(row)
      );
    case "join_stage":
      // The Activity summary of a product recorded on a resolved Stage
      if (row.new_value) return `added «${label}» to Stage «${row.new_value}»`;
    // A row with no handle reads the default line.
    // falls through
    default:
      return `${op || "changed"} «${label}»${_runSuffix(row)}`;
  }
}

/** Count distinct members and name a source when their snapshots agree. */
function _flagCascadeMembers(row: Pick<ChangeRow, "new_value">) {
  if (!row.new_value) {
    return null;
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(row.new_value);
  } catch {
    return null;
  }
  if (parsed === null) {
    return null;
  }
  const payload = parsed as Record<string, unknown>;
  const summarize = (kind: string, field: string) => {
    const members = Array.isArray(payload[kind]) ? payload[kind] as unknown[] : [];
    const unique = new Map(members.map((member, index) => {
      const entry = member as Record<string, unknown> | null;
      return [entry?.uid ?? index, entry?.[field]];
    }));
    const labels = new Set(unique.values());
    const [label] = labels;
    return {
      count: unique.size,
      source(preposition: "from" | "to", legacyAnchor?: string): string {
        if (labels.size === 1 && typeof label === "string" && label) {
          return ` ${preposition} «${label}»`;
        }
        return payload.cause == null && legacyAnchor ? ` from «${legacyAnchor}»` : "";
      },
    };
  };
  return {
    cause: payload.cause,
    stamped: summarize("stamped", "source_label"),
    cleared: summarize("cleared", "old_source_label"),
    repointed: summarize("repointed", "source_label"),
  };
}

function _runSuffix(row: ChangeRow): string {
  return row.config_run_count && row.config_run_count > 1
    ? ` ×${row.config_run_count}`
    : "";
}

/**
 * The one-line summary for a collapsed propagation cascade: the source
 * node, the propagation verb, and the downstream count — "«X» flagged → N
 * downstream affected". A since-deleted source (null anchor) reads generically
 * as "upstream …". The affected nodes themselves are the row's drill-down.
 */
export function cascadeSummary(row: ChangeRow): string {
  const n = row.cascade_affected_count ?? (row.cascade_affected ? row.cascade_affected.length : 0);
  const node = humanizeLabel(row.node_label_snapshot);
  if (row.cascade_kind === "produce") {
    // A prenode's 1:N node production — "N nodes produced from prenode «X»".
    const anchor = node ? `prenode «${node}»` : "a prenode";
    return `${n} node${n === 1 ? "" : "s"} produced from ${anchor}`;
  }
  if (row.cascade_kind === "verify") {
    // A promotion cascade — reviewing/unlocking «X» auto-verified N dependents.
    const head = node ? `«${node}»` : "an upstream node";
    return `${head} → ${n} downstream verified`;
  }
  if (row.cascade_kind === "unflag") {
    // Clearing a flag tip cascaded unflags (+ promotions) to its subtree.
    const head = node ? `«${node}» flag cleared` : "flag cleared upstream";
    return `${head} → ${n} downstream affected`;
  }
  // "unverified", not "unlocked": the walk recurses, and past the first ring the
  // node that lost trust was demoted rather than unlocked.
  const verb =
    row.cascade_kind === "modify"
      ? "modified"
      : row.cascade_kind === "delete"
        ? "deleted"
        : row.cascade_kind === "unverify"
          ? "unverified"
          : "flagged";
  const head = node ? `«${node}» ${verb}` : `upstream ${verb}`;
  return `${head} → ${n} downstream affected`;
}

/** The title of a judgment run's expand control. */
// The title of a judgment run's expand control
export const JUDGMENT_RUN_EXPAND_TITLE = "Show what was judged";

/** The order a run's line counts mixed kinds in. */
const JUDGED_KIND_ORDER = ["node", "prenode", "file", "target_completion"];

/** What a run's line calls `n` things of one kind. */
// The names of what a judgment run's line in the Activity feed counts, by kind
function judgedKindNoun(kind: string, n: number): string {
  const one = n === 1;
  switch (kind) {
    case "node":
      return one ? "node" : "nodes";
    case "prenode":
      return one ? "draft" : "drafts";
    case "file":
      return one ? "file" : "files";
    case "target_completion":
      return one ? "target completion" : "target completions";
    default:
      return kind;
  }
}

/** "N VERDICT, …" over the items, the least severe verdict first. */
// The verdicts and their counts on a judgment run's line in the Activity feed
function verdictCounts(items: JudgmentRunItem[]): string {
  const counts = new Map<string, number>();
  for (const item of items) {
    const verdict = item.verdict ?? "";
    counts.set(verdict, (counts.get(verdict) ?? 0) + 1);
  }
  const order: string[] = [...VERDICT_MEMBERS].reverse();
  const known = order.filter((verdict) => counts.has(verdict));
  const others = [...counts.keys()].filter((verdict) => !order.includes(verdict));
  return [...known, ...others].map((verdict) => `${counts.get(verdict)} ${verdict}`).join(", ");
}

/** ", N verified downstream", "more" where the entry verified an item of its own. */
// The count verified downstream on a judgment's line in the Activity feed
function downstreamSuffix(row: ChangeRow, items: JudgmentRunItem[]): string {
  const n = row.run_verified_downstream ?? 0;
  if (n <= 0) {
    return "";
  }
  return items.some((item) => item.effect === "verified")
    ? `, ${n} more verified downstream`
    : `, ${n} verified downstream`;
}

/**
 * The one line of a judgment entry (`operation === "judgment_run"`). A
 * dispatch's run counts what it judged and their verdicts — "judged 12 nodes:
 * 10 NOISSUE, 2 WARNING (2 flagged), 3 more verified downstream" — and a
 * judgment no dispatch wrote reads as itself, with what it did in brackets:
 * "judged «X»: NOISSUE (verified, flag cleared)".
 */
export function judgmentRunSummary(row: ChangeRow): string {
  const items = row.run_items ?? [];
  const downstream = downstreamSuffix(row, items);
  if (!row.run_session) {
    const item = items[0];
    if (!item) {
      return changeSummary(row);
    }
    const label = item.label ?? SNAPSHOT_FALLBACK;
    // The line of a judgment no dispatch wrote
    const subject =
      item.kind === "file"
        ? `file «${label}»`
        : item.kind === "target_completion"
          ? `target completion «${label}»`
          : `«${label}»`;
    const did: string[] = [];
    if (item.effect === "verified" || item.effect === "reviewed" || item.effect === "flagged") {
      did.push(item.effect);
    }
    if (item.cleared_flag) {
      did.push("flag cleared");
    }
    const brackets = did.length ? ` (${did.join(", ")})` : "";
    return `judged ${subject}: ${item.verdict ?? ""}${brackets}${downstream}`;
  }
  const kinds = JUDGED_KIND_ORDER.filter((kind) => items.some((item) => item.kind === kind));
  for (const item of items) {
    if (!kinds.includes(item.kind)) kinds.push(item.kind);
  }
  const verdicts = verdictCounts(items);
  const flagged = items.filter((item) => item.effect === "flagged").length;
  // The line of a dispatch's judgment run
  const flaggedText = flagged ? ` (${flagged} flagged)` : "";
  if (kinds.length > 1) {
    const perKind = kinds
      .map((kind) => {
        const n = items.filter((item) => item.kind === kind).length;
        return `${n} ${judgedKindNoun(kind, n)}`;
      })
      .join(", ");
    return `judged ${items.length} items: ${perKind} — ${verdicts}${flaggedText}${downstream}`;
  }
  const noun = judgedKindNoun(kinds[0] ?? "node", items.length);
  return `judged ${items.length} ${noun}: ${verdicts}${flaggedText}${downstream}`;
}

/** One line of an expanded run, in three parts so the label can be a link:
 *  `before` + «label» + `after`, as "target completion «T» — WARNING" or
 *  "«X» — NOISSUE, verified, flag cleared". */
export function judgmentItemLine(item: JudgmentRunItem): {
  before: string;
  label: string;
  after: string;
} {
  // An item of an expanded judgment run
  const before = item.kind === "target_completion" ? "target completion " : "";
  const parts = [item.verdict ?? ""];
  if (item.effect === "verified" || item.effect === "reviewed" || item.effect === "flagged") {
    parts.push(item.effect);
  }
  if (item.cleared_flag) {
    parts.push("flag cleared");
  }
  return { before, label: item.label ?? SNAPSHOT_FALLBACK, after: ` — ${parts.join(", ")}` };
}

/** What a judged item's link opens: a node or a draft by its label, a target
 *  by its id; nothing for a file. */
export function judgmentItemLink(
  item: JudgmentRunItem,
): { kind: "node"; label: string } | { kind: "target"; targetId: string } | { kind: "none" } {
  if (!item.ref || item.kind === "file") {
    return { kind: "none" };
  }
  return item.kind === "target_completion"
    ? { kind: "target", targetId: item.ref }
    : { kind: "node", label: item.ref };
}

/**
 * Ephemeral category visibility (spec "Activity pulse" filtering). The persistent
 * per-type filter is applied server-side (the `operations` query param), so this
 * pure-view layer is binary and never squashes the per-type settings:
 *   visible = (no solo, or this *is* the soloed category) AND (not hidden).
 */
export function categoryVisible(
  categoryId: string,
  hidden: Record<string, boolean>,
  solo: string | null
): boolean {
  if (solo) {
    return categoryId === solo;
  }
  return hidden[categoryId] !== true;
}

// ---- Targets board --------------------------------------------------------

/**
 * The persisted user ordering reconciled against the live id set: kept ids in
 * their saved order, then any newly-arrived ids appended in backend (created_at)
 * order. Drops ids no longer present. This is what the dashboard writes back to
 * `workspaceState` after each fetch so the store never drifts.
 */
export function reconcileOrder(savedOrder: string[], currentIds: string[]): string[] {
  const currentSet = new Set(currentIds);
  const savedSet = new Set(savedOrder);
  const kept = savedOrder.filter((id) => currentSet.has(id));
  const appended = currentIds.filter((id) => !savedSet.has(id));
  return [...kept, ...appended];
}

/** Order the target rows by a (reconciled) id order; rows not listed trail. */
export function orderTargets(rows: TargetRow[], order: string[]): TargetRow[] {
  const byId = new Map(rows.map((row) => [row.id, row]));
  const out: TargetRow[] = [];
  const seen = new Set<string>();
  for (const id of order) {
    const row = byId.get(id);
    if (row) {
      out.push(row);
      seen.add(id);
    }
  }
  for (const row of rows) {
    if (!seen.has(row.id)) {
      out.push(row);
    }
  }
  return out;
}

/**
 * Move `dragId` to just before/after `targetId` in the order (a drag/drop). The
 * dragged id is removed first, so dropping onto its own neighbour is stable.
 */
export function moveInOrder(
  order: string[],
  dragId: string,
  targetId: string,
  place: "before" | "after"
): string[] {
  if (dragId === targetId) {
    return order.slice();
  }
  const without = order.filter((id) => id !== dragId);
  const index = without.indexOf(targetId);
  if (index < 0) {
    return order.slice();
  }
  const at = place === "after" ? index + 1 : index;
  return [...without.slice(0, at), dragId, ...without.slice(at)];
}

export interface DependencyStatus {
  label: string;
  state: string | null;
  /** A dependency is satisfied once its target is completed. */
  complete: boolean;
  /** Whether the dependency label resolves to a known target. */
  known: boolean;
}

/** Resolve a target's advisory dependencies against the full target set. The
 *  backend serves dependencies as the referenced targets' authored labels, so
 *  they resolve by label. */
export function targetDepStatus(row: TargetRow, byLabel: Map<string, TargetRow>): DependencyStatus[] {
  return (row.dependencies || []).map((label) => {
    const dep = byLabel.get(label);
    return {
      label,
      state: dep?.state ?? null,
      complete: dep?.state === "completed",
      known: Boolean(dep),
    };
  });
}

/** The unsatisfied advisory dependencies (drives the warning icon/mouseover). */
export function unmetDependencies(row: TargetRow, byLabel: Map<string, TargetRow>): DependencyStatus[] {
  return targetDepStatus(row, byLabel).filter((dep) => !dep.complete);
}

/** Display partition over the reconciled order: targets with no unmet advisory
 *  dependencies float above gated ones, so startable work always tops the
 *  board. Relative order inside each group is preserved — the user's drag
 *  order still decides ties, and the persisted order itself never changes. */
export function partitionByGating<T extends { unmetCount: number }>(cards: T[]): T[] {
  return [
    ...cards.filter((card) => card.unmetCount === 0),
    ...cards.filter((card) => card.unmetCount > 0),
  ];
}

/** Case/spacing-insensitive dependency-label key, mirroring the backend's
 *  `_target_label_key` (trim, collapse internal whitespace, casefold) so a
 *  host-side dependent lookup agrees with how the store matches dependencies. */
export function dependencyLabelKey(label: string): string {
  return label.trim().replace(/\s+/g, " ").toLowerCase();
}

/** The labels of targets that depend on `target` (i.e. list `target.label` among
 *  their dependencies). Used to warn before a delete drops those dependencies.
 *  Matching is label-key based, the store's dependency-resolution contract. */
export function dependentLabels(target: TargetRow, all: TargetRow[]): string[] {
  const key = dependencyLabelKey(target.label);
  return all
    .filter((t) => t.id !== target.id)
    .filter((t) => (t.dependencies || []).some((dep) => dependencyLabelKey(dep) === key))
    .map((t) => t.label);
}

/** How many Stage handles the confirmation names before it starts counting. */
const CONFIRM_HANDLE_LIST_CAP = 6;

/** "a", "a and b", "a, b and c" — for a sentence, not a bullet list. */
function _sentenceList(parts: string[]): string {
  if (parts.length <= 1) {
    return parts.join("");
  }
  return `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}

/** The clause naming what a delete removes besides the target row, or "" when
 *  the target carried nothing. `removes` is the route's dry-run inventory, so the
 *  user confirms against exactly what the delete then takes. */
function _removalClause(removes?: TargetDeleteRemovals): string {
  const husks = removes?.husks ?? [];
  const stages = removes?.stages ?? [];
  const products = stages.reduce((sum, stage) => sum + (stage.products?.length ?? 0), 0);
  const parts: string[] = [];
  if (stages.length) {
    const named = stages.slice(0, CONFIRM_HANDLE_LIST_CAP).map((s) => `“${s.draft_handle}”`);
    const rest = stages.length - named.length;
    const list = rest > 0 ? `${named.join(", ")} and ${rest} more` : named.join(", ");
    parts.push(`${stages.length} abandoned Stage${stages.length === 1 ? "" : "s"} (${list})`);
  }
  if (husks.length) {
    parts.push(`${husks.length} prenode husk${husks.length === 1 ? "" : "s"}`);
  }
  if (products) {
    parts.push(
      `the record${products === 1 ? "" : "s"} of ${products} resolved product${products === 1 ? "" : "s"}`
    );
  }
  if (!parts.length) {
    return "";
  }
  return `\n\nIt also removes ${_sentenceList(parts)}.`;
}

/** The modal delete-confirmation prompt for a target, warning when other targets
 *  depend on it (their dependency is dropped on delete — the store repairs it)
 *  and naming what the delete takes with the target row. `dependents` is the
 *  output of `dependentLabels`; `removes` is `previewTargetDelete`'s inventory. */
export function deleteConfirmationMessage(
  label: string,
  dependents: string[],
  removes?: TargetDeleteRemovals
): string {
  const base = `Delete target "${label}"? This cannot be undone.`;
  const removals = _removalClause(removes);
  if (!dependents.length) {
    return `${base}${removals}`;
  }
  const noun = dependents.length === 1 ? "target depends" : "targets depend";
  const list = dependents.map((d) => `“${d}”`).join(", ");
  return (
    `${base}\n\n${dependents.length} other ${noun} on it (${list}). ` +
    `Deleting it will drop that dependency from ${dependents.length === 1 ? "it" : "them"}.` +
    removals
  );
}

/** The modal confirm prompt for accepting a blocked target's result as complete.
 *  `accept-blocked` is human-exclusive precisely because it converts a blocker
 *  into a completion, so the prompt states what the alternative (a plan-changing
 *  edit) would have cost and what accepting forecloses. */
export function acceptBlockedConfirmationMessage(label: string): string {
  return (
    `Accept the blocked result for "${label}" and complete it?\n\n` +
    `The blocker stands — you are judging it non-essential and the result good ` +
    `enough. The target completes at its current revision, so the work already ` +
    `done stays current (unlike a plan-changing edit, which starts a fresh ` +
    `revision and supersedes it). Completion is not directly reversible: ` +
    `continuing later is Resume (same revision) or a plan-changing edit (fresh ` +
    `revision).`
  );
}

/** The modal confirm prompt for resuming a blocked or completed target on the
 *  same revision. Continuing and revising are different decisions, so the prompt
 *  names the other exit and what separates them: resume answers a question and
 *  continues, an edit changes the plan and starts a fresh revision. */
export function resumeConfirmationMessage(label: string): string {
  return (
    `Resume "${label}" on the same revision?\n\n` +
    `The plan is unchanged — you are answering what the loop stopped on, not ` +
    `revising the target. Nothing is superseded: the revision holds, and the ` +
    `loop's briefs, reports, and judgments stay linked, so the next round ` +
    `continues where it left off. Edit the target instead when the plan itself ` +
    `has to change; a substantive edit starts a fresh revision, supersedes the ` +
    `loop's work, and re-readies the target.`
  );
}

/** The target content fields whose edit supersedes produced work, so editing one
 *  under a live dispatch has to stop that dispatch first. The rest — label,
 *  type, suggested nodes/artifacts, dependencies, plan flag — adjust priority or
 *  hints and save straight through. */
const SUPERSEDING_TARGET_FIELDS: ReadonlySet<string> = new Set([
  "deliverables",
  "suggested_stages",
  "one_off_instructions",
]);

/** Whether editing `field` on a target must stop the dispatch first.
 *  The store refuses a content edit, for every actor, while an open
 *  current-revision brief makes a subagent's work real; the row's
 *  `dispatch_in_motion` is that fact, served. An `inflight` target whose round
 *  has fully reported takes the edit — it stages or applies as on any worked
 *  target — so it is not intercepted. A row that does not carry the fact (a
 *  write's returned row) falls back to the state: `inflight` is the state a
 *  brief write enters, so it is the conservative reading. */
export function editRequiresLoopSupersede(
  state: string | undefined,
  field: string,
  dispatchInMotion?: boolean,
): boolean {
  if (!SUPERSEDING_TARGET_FIELDS.has(field)) {
    return false;
  }
  if (typeof dispatchInMotion === "boolean") {
    return dispatchInMotion;
  }
  return state === "inflight";
}

/** The modal confirm prompt for editing a target whose loop is still running.
 *  Named for what the primary action does: it declares the dispatch failed —
 *  stopping the loop — and then applies the edit, which starts a fresh revision
 *  when the loop already reported rounds. Running subagents are lost; that is the
 *  decision being taken, so the prompt says so rather than leaving it to be
 *  discovered. */
export function supersedeLoopConfirmationMessage(label: string, state: string): string {
  const running =
    state === "inflight"
      ? "A subagent is working this target's current revision"
      : "This target is queued for dispatch";
  return (
    `Edit "${label}" and supersede its running loop?\n\n` +
    `${running}. Saving this change stops the loop and applies your edit; any ` +
    `rounds already reported are superseded on a fresh revision (preserved as ` +
    `history, not deleted). Any work the running subagent has not reported is ` +
    `lost.\n\n` +
    `To keep the loop, cancel and wait for it to report.`
  );
}

/** The modal confirm prompt for hand-completing a target. The click is the
 *  sign-off that replaces the completion gates, so it is taken explicitly. */
export function handCompleteConfirmationMessage(label: string): string {
  return `Mark "${label}" completed? No more work will be done on this target.`;
}

/** Whether a target's card marks an incomplete report in place of its state.
 *  The fact is the engine's `incomplete_report` on the row: the target is in
 *  flight, no dispatch is in motion on it, and its loop's closing report came back
 *  incomplete. The state stays `inflight`, so the card's controls are an
 *  in-flight card's. A row without the key (an older engine) is unmarked. */
export function targetMarksIncompleteReport(
  row: Pick<TargetRow, "state" | "incomplete_report">,
): boolean {
  return row.state === "inflight" && row.incomplete_report === true;
}

/** The target's suggested nodes that are currently flagged — folds into the same
 *  ⚠ warning as unmet dependencies. */
export function flaggedSuggestedNodes(row: TargetRow, flagged: ReadonlySet<string>): string[] {
  return (row.suggested_nodes || []).filter((label) => flagged.has(label));
}

/**
 * Completed targets the human has signed off (confirm-done) — those with no live
 * `target_completed:<id>` inbox item left (acking the gate filtered it out). They
 * retire to the board's collapsed Done section; un-acked completions stay in the
 * main list wearing the `✓?` affordance.
 */
export function confirmedCompletedIds(
  targets: TargetRow[],
  attentionItems: AttentionItem[]
): Set<string> {
  const pending = new Set(
    attentionItems
      .filter((item) => item.type === "target_completed")
      .map((item) => String(item.deep_link?.target_id ?? "")
        || item.id.replace(/^target_completed:/, ""))
  );
  const confirmed = new Set<string>();
  for (const target of targets) {
    if (target.state === "completed" && !pending.has(target.id)) {
      confirmed.add(target.id);
    }
  }
  return confirmed;
}
