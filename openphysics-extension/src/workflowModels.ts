import {
  RoleDescriptor,
  StaffConfig,
  StaffMember,
  StaffSlot
} from "./types";

const BOOTSTRAP_MAIN_UID = "00000000-0000-4000-8000-000000000001";

export interface StaffSerializerNotice {
  uid: string;
  reason: string;
  message: string;
}

export interface StaffSerializerResult {
  staff: StaffConfig;
  notices: StaffSerializerNotice[];
}

/** Make sure the on-disk shape is a list of well-formed entries. */
export function normalizeStaff(value: unknown, roles: RoleDescriptor[]): StaffConfig {
  // Critic roles (reviews set) are induced, not user-staffable; a stale config
  // that staffed one has it stripped here so the (hidden-checkbox) role does not
  // strand in the draft.
  const staffable = new Set(roles.filter(r => !r.reviews).map(r => r.role_id));
  const order = roleOrderMap(roles);
  const list = Array.isArray(value) ? value : [];
  const normalized: StaffConfig = [];
  let mainSeen = false;
  for (const raw of list) {
    if (!isRecord(raw)) continue;
    const slot: StaffSlot = raw.slot === "subagent" ? "subagent" : "main";
    const uid = typeof raw.uid === "string" && raw.uid ? raw.uid : "";
    if (!uid) continue;
    if (slot === "main") {
      if (mainSeen) continue;
      mainSeen = true;
    }
    const rolesList = Array.isArray(raw.roles)
      ? Array.from(new Set(raw.roles.map(r => String(r)).filter(r => staffable.has(r))))
      : [];
    rolesList.sort((a, b) => (order.get(a) ?? 100) - (order.get(b) ?? 100) || a.localeCompare(b));
    normalized.push({
      uid,
      slot,
      enabled: slot === "main" ? true : raw.enabled !== false,
      roles: rolesList,
      model: stringOrNull(raw.model),
      effort: stringOrNull(raw.effort)
    });
  }
  if (!mainSeen) {
    normalized.unshift({
      uid: BOOTSTRAP_MAIN_UID,
      slot: "main",
      enabled: true,
      roles: ["orchestrator"],
      model: null,
      effort: null
    });
  }
  return normalized;
}

/**
 * Convert UI-state staff entries (which may include in-progress invalid rows)
 * to a committable staff list. Drops invalid rows per the doc's UI vs system
 * contract; returns the dropped-row notices so the caller can surface a toast.
 */
export function serializeStaff(
  draft: StaffConfig,
  roles: RoleDescriptor[]
): StaffSerializerResult {
  const known = new Set(roles.map(r => r.role_id));
  const critics = new Set(roles.filter(r => r.reviews).map(r => r.role_id));
  const order = roleOrderMap(roles);
  const notices: StaffSerializerNotice[] = [];
  const seenSets = new Map<string, string>();
  const out: StaffConfig = [];
  for (const entry of draft) {
    const filteredRoles = entry.roles.filter(r => known.has(r) && !critics.has(r));
    const droppedUnknown = entry.roles.filter(r => !known.has(r));
    const droppedCritics = entry.roles.filter(r => critics.has(r));
    if (droppedUnknown.length) {
      notices.push({
        uid: entry.uid,
        reason: "unknown_role",
        message: `Removed unknown role(s) ${droppedUnknown.join(", ")} from staff entry.`
      });
    }
    if (droppedCritics.length) {
      notices.push({
        uid: entry.uid,
        reason: "critic_not_staffable",
        message: `Removed Critic role(s) ${droppedCritics.join(", ")}; Critics are induced from their author, not staffed.`
      });
    }
    if (filteredRoles.length === 0) {
      // Empty rows are dropped silently for the always-empty subagent
      // placeholder; only notify when a previously-populated row got emptied.
      if (entry.roles.length > 0) {
        notices.push({
          uid: entry.uid,
          reason: "empty_roles",
          message: "Removed staff entry with no roles."
        });
      }
      continue;
    }
    filteredRoles.sort((a, b) => (order.get(a) ?? 100) - (order.get(b) ?? 100) || a.localeCompare(b));
    if (entry.slot === "subagent") {
      const key = filteredRoles.join("|");
      if (seenSets.has(key)) {
        notices.push({
          uid: entry.uid,
          reason: "duplicate_role_set",
          message: `Removed staff entry with duplicate role set [${filteredRoles.join(", ")}].`
        });
        continue;
      }
      seenSets.set(key, entry.uid);
    }
    out.push({
      uid: entry.uid,
      slot: entry.slot,
      enabled: entry.slot === "main" ? true : entry.enabled !== false,
      roles: filteredRoles,
      model: entry.model ?? null,
      effort: entry.effort ?? null
    });
  }
  return { staff: out, notices };
}

/**
 * Signature of the induction-relevant staff state (slot + enabled + sorted roles
 * per member). Critic induction depends only on which authors are staffed, not
 * on model/effort, so a per-keystroke model edit yields the same signature and
 * the panel can skip a redundant preview round-trip.
 */
export function inductionSignature(staff: StaffConfig): string {
  return staff
    .map(m => `${m.slot}:${m.enabled !== false ? 1 : 0}:${[...m.roles].sort().join(",")}`)
    .sort()
    .join("|");
}

/** Live UI flag: are subagent cards permitted, given the main card's roles? */
export function mainCanOrchestrate(staff: StaffConfig, roles: RoleDescriptor[]): boolean {
  const main = staff.find(m => m.slot === "main");
  if (!main) return false;
  const flag = new Map(roles.map(r => [r.role_id, r.can_orchestrate] as const));
  return main.roles.some(r => flag.get(r) === true);
}

/** UID generator suitable for new staff cards (kebab UUID-shaped). */
export function freshStaffUid(): string {
  // Browser globals (the panel's vscode webview includes crypto.randomUUID).
  const g: any = globalThis as any;
  if (g.crypto?.randomUUID) {
    return g.crypto.randomUUID();
  }
  // Deterministic-enough fallback when crypto is unavailable in tests.
  const h = (n: number) => n.toString(16).padStart(2, "0");
  const bytes = Array.from({ length: 16 }, () => Math.floor(Math.random() * 256));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  return [
    bytes.slice(0, 4).map(h).join(""),
    bytes.slice(4, 6).map(h).join(""),
    bytes.slice(6, 8).map(h).join(""),
    bytes.slice(8, 10).map(h).join(""),
    bytes.slice(10, 16).map(h).join("")
  ].join("-");
}

/**
 * What a delegable workflow leaf actually amounts to right now.
 *
 * `workflow.full_auto` is an overlay, not a rewrite: the gates read the leaf
 * OR the umbrella, and the leaf keeps its own stored value underneath so
 * switching the umbrella off restores the prior regime. Anything stating a
 * consequence of the setting — what agents may do, what is read-only — has to
 * say what is true, so it reads this rather than the leaf. The checkboxes that
 * *edit* a leaf keep showing the leaf itself: that is the value they write.
 */
export function effectiveWorkflowFlag(
  workflow: Record<string, unknown> | undefined,
  leaf: string
): boolean {
  return Boolean(workflow?.[leaf]) || Boolean(workflow?.full_auto);
}

export function workflowWithToggle(settings: Record<string, unknown>, key: string, enabled: boolean): Record<string, unknown> {
  const workflow = isRecord(settings.workflow) ? { ...settings.workflow } : {};
  workflow[key] = enabled;
  return { ...settings, workflow };
}

function roleOrderMap(roles: RoleDescriptor[]): Map<string, number> {
  return new Map(roles.map(r => [r.role_id, r.display_order] as const));
}

function stringOrNull(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}
