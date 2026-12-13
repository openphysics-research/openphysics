import test from "node:test";
import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import { RoleDescriptor } from "../types";
import {
  freshStaffUid,
  inductionSignature,
  mainCanOrchestrate,
  effectiveWorkflowFlag,
  normalizeStaff,
  serializeStaff,
  workflowWithToggle
} from "../workflowModels";

// Test fixture stand-in for the live /skills/authoring/roles payload. Mirrors
// the four bundled roles' display_order / must_be_main / can_orchestrate
// frontmatter so the staff-shape invariants can be exercised in isolation.
const ROLES: RoleDescriptor[] = [
  { role_id: "orchestrator", display_name: "Orchestrator", display_order: 1, must_be_main: true, can_orchestrate: true },
  { role_id: "calculator", display_name: "Calculator", display_order: 10, must_be_main: false, can_orchestrate: false },
  { role_id: "calculator-critic", display_name: "Calculator-Critic", display_order: 11, must_be_main: false, can_orchestrate: false, reviews: "calculator" },
  { role_id: "curator", display_name: "Curator", display_order: 20, must_be_main: false, can_orchestrate: false },
  { role_id: "reviewer", display_name: "Reviewer", display_order: 30, must_be_main: false, can_orchestrate: false }
];

test("normalizeStaff seeds a main entry when input is missing", () => {
  const staff = normalizeStaff(undefined, ROLES);
  assert.equal(staff.length, 1);
  assert.equal(staff[0].slot, "main");
  assert.deepEqual(staff[0].roles, ["orchestrator"]);
});

test("normalizeStaff drops unknown roles and sorts by display_order", () => {
  const staff = normalizeStaff([
    { uid: "main-1", slot: "main", enabled: true, roles: ["orchestrator"] },
    { uid: "sub-1", slot: "subagent", enabled: true, roles: ["curator", "calculator", "unknown"] }
  ], ROLES);
  const sub = staff.find(m => m.slot === "subagent")!;
  assert.deepEqual(sub.roles, ["calculator", "curator"]);
});

test("normalizeStaff strips Critic roles (induced, not staffable)", () => {
  const staff = normalizeStaff([
    { uid: "main-1", slot: "main", enabled: true, roles: ["orchestrator"] },
    { uid: "sub-1", slot: "subagent", enabled: true, roles: ["calculator", "calculator-critic"] }
  ], ROLES);
  const sub = staff.find(m => m.slot === "subagent")!;
  assert.deepEqual(sub.roles, ["calculator"]);
});

test("serializeStaff drops a staffed Critic role with a notice", () => {
  // Build the draft directly (normalizeStaff would already strip the critic).
  const draft = [
    { uid: "main-1", slot: "main" as const, enabled: true, roles: ["orchestrator"], model: null, effort: null },
    { uid: "sub-1", slot: "subagent" as const, enabled: true, roles: ["calculator", "calculator-critic"], model: null, effort: null }
  ];
  const { staff, notices } = serializeStaff(draft, ROLES);
  const sub = staff.find(m => m.slot === "subagent")!;
  assert.deepEqual(sub.roles, ["calculator"]);
  assert.ok(notices.some(n => n.reason === "critic_not_staffable"));
});

test("normalizeStaff collapses duplicate main entries", () => {
  const staff = normalizeStaff([
    { uid: "a", slot: "main", enabled: true, roles: ["orchestrator"] },
    { uid: "b", slot: "main", enabled: true, roles: ["calculator"] }
  ], ROLES);
  assert.equal(staff.filter(m => m.slot === "main").length, 1);
  assert.equal(staff[0].uid, "a");
});

test("serializeStaff drops empty subagent rows silently and notifies on duplicates", () => {
  const draft = normalizeStaff([
    { uid: "main-1", slot: "main", enabled: true, roles: ["orchestrator"] },
    { uid: "sub-a", slot: "subagent", enabled: true, roles: ["calculator", "curator"] },
    { uid: "sub-b", slot: "subagent", enabled: true, roles: ["curator", "calculator"] },
    { uid: "sub-empty", slot: "subagent", enabled: true, roles: [] }
  ], ROLES);
  const { staff, notices } = serializeStaff(draft, ROLES);
  assert.equal(staff.length, 2); // main + sub-a; sub-b dropped (duplicate); sub-empty dropped silently
  const dupNotice = notices.find(n => n.reason === "duplicate_role_set");
  assert.ok(dupNotice);
  assert.equal(dupNotice!.uid, "sub-b");
  // The always-empty placeholder should not produce a notice (its prior roles list was empty).
  assert.equal(notices.find(n => n.reason === "empty_roles" && n.uid === "sub-empty"), undefined);
});

test("mainCanOrchestrate reflects the main card's role frontmatter flags", () => {
  const orchestratorMain = normalizeStaff([
    { uid: "m", slot: "main", enabled: true, roles: ["orchestrator"] }
  ], ROLES);
  assert.equal(mainCanOrchestrate(orchestratorMain, ROLES), true);

  const calculatorMain = normalizeStaff([
    { uid: "m", slot: "main", enabled: true, roles: ["calculator"] }
  ], ROLES);
  assert.equal(mainCanOrchestrate(calculatorMain, ROLES), false);
});

test("freshStaffUid produces uuid-shaped identifiers", () => {
  const uid = freshStaffUid();
  assert.match(uid, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
});

test("freshStaffUid falls back to a v4 UUID when crypto is unavailable", () => {
  // Node exposes globalThis.crypto.randomUUID by default, so freshStaffUid never
  // exercises its manual byte-assembly fallback in tests unless we remove crypto.
  const g: any = globalThis as any;
  const original = Object.getOwnPropertyDescriptor(g, "crypto");
  Object.defineProperty(g, "crypto", { value: undefined, configurable: true, writable: true });
  try {
    const uid = freshStaffUid();
    assert.match(uid, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
  } finally {
    if (original) {
      Object.defineProperty(g, "crypto", original);
    } else {
      delete g.crypto;
    }
  }
});

test("workflow toggle helper preserves settings shape", () => {
  const next = workflowWithToggle(
    { provider: "codex", workflow: { flag_repair_mode: false } },
    "flag_repair_mode",
    true,
  );

  assert.equal(next.provider, "codex");
  assert.deepEqual(next.workflow, { flag_repair_mode: true });
});

test("inductionSignature ignores model/effort but reflects role changes", () => {
  const base = [
    { uid: "main", slot: "main" as const, enabled: true, roles: ["orchestrator"], model: null, effort: null },
    { uid: "a", slot: "subagent" as const, enabled: true, roles: ["calculator", "curator"], model: "m1", effort: "high" }
  ];
  // Same roles, different model/effort → same signature (no redundant preview).
  const sameRoles = base.map(m => ({ ...m, model: "DIFFERENT", effort: "low" }));
  assert.equal(inductionSignature(base), inductionSignature(sameRoles));
  // Role order does not matter (canonicalized).
  const reordered = base.map(m => ({ ...m, roles: [...m.roles].reverse() }));
  assert.equal(inductionSignature(base), inductionSignature(reordered));
  // A role change → different signature.
  const roleChanged = base.map(m => m.uid === "a" ? { ...m, roles: ["calculator"] } : m);
  assert.notEqual(inductionSignature(base), inductionSignature(roleChanged));
  // An enabled flip → different signature.
  const disabled = base.map(m => m.uid === "a" ? { ...m, enabled: false } : m);
  assert.notEqual(inductionSignature(base), inductionSignature(disabled));
});

// The umbrella setting delegates each autonomy leaf without rewriting it, so
// anything stating a consequence has to read the pair, not the leaf alone.
test("a workflow leaf is in force when it is set, or when the umbrella is", () => {
  assert.equal(effectiveWorkflowFlag({ auto_node_edits: true }, "auto_node_edits"), true);
  assert.equal(effectiveWorkflowFlag({ auto_node_edits: false }, "auto_node_edits"), false);
  assert.equal(
    effectiveWorkflowFlag({ auto_node_edits: false, full_auto: true }, "auto_node_edits"),
    true,
    "the umbrella raises a leaf that is stored off"
  );
  assert.equal(
    effectiveWorkflowFlag({ auto_node_edits: true, full_auto: false }, "auto_node_edits"),
    true,
    "and never lowers one that is stored on"
  );
});

test("an absent workflow block or leaf reads as off", () => {
  assert.equal(effectiveWorkflowFlag(undefined, "auto_node_edits"), false);
  assert.equal(effectiveWorkflowFlag({}, "auto_flag_clearing"), false);
  assert.equal(effectiveWorkflowFlag({ full_auto: true }, "auto_flag_clearing"), true);
});

test("each leaf is read on its own name", () => {
  const workflow = { auto_node_edits: true, auto_flag_clearing: false };
  assert.equal(effectiveWorkflowFlag(workflow, "auto_node_edits"), true);
  assert.equal(effectiveWorkflowFlag(workflow, "auto_flag_clearing"), false);
});

// `flag_repair_mode` is the mirror image: a scope on one flagged node rather
// than a decision handed over, so the umbrella must not reach it. The helper
// ORs `full_auto` into whatever leaf it is given — that is its whole job — so
// the property cannot be stated as a return value. It is stated as a rule over
// the source instead, which is also where the regression arrives: a sweep that
// renames the old `repair_mode` argument lands wherever that argument was, not
// inside any one function a unit test exercises.
test("no production source reads flag_repair_mode through the umbrella helper", () => {
  const roots = [path.join(process.cwd(), "src")];
  const offenders: string[] = [];
  let scanned = 0;
  while (roots.length) {
    const dir = roots.pop() as string;
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        if (entry.name !== "test") roots.push(full);
        continue;
      }
      if (!entry.name.endsWith(".ts")) continue;
      scanned += 1;
      const text = fs.readFileSync(full, "utf8");
      const pattern = /effectiveWorkflowFlag\s*\([^)]*["'`]flag_repair_mode["'`]/g;
      if (pattern.test(text)) offenders.push(path.relative(process.cwd(), full));
    }
  }
  assert.ok(scanned > 0, "scanned no sources — the rule would pass vacuously");
  assert.deepEqual(
    offenders,
    [],
    "workflow.flag_repair_mode is not an autonomy leaf and workflow.full_auto does not " +
      "cover it; effectiveWorkflowFlag ORs the umbrella into every leaf it is given. " +
      "Read Boolean(workflow.flag_repair_mode) straight off the mapping instead."
  );
});

test("the leaf outside the umbrella is still read somewhere, bare", () => {
  // Guards the rule above from passing because the read vanished rather than
  // because it is correct.
  const panel = fs.readFileSync(
    path.join(process.cwd(), "src", "panels", "nodeInspectorPanel.ts"),
    "utf8"
  );
  assert.match(panel, /Boolean\(workflow\.flag_repair_mode\)/);
});
