import test from "node:test";
import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import {
  readinessLinkDestination,
  sharingLinkFocus,
  acceptBlockedConfirmationMessage,
  handCompleteConfirmationMessage,
  DAEMON_DOWN_ITEM_ID,
  attentionInlineResolve,
  attentionPrimaryAction,
  attentionTypeIcon,
  skillTokenSegments,
  attributionCue,
  badgeTier,
  cascadeSummary,
  categoryVisible,
  changeCategory,
  changeSummary,
  collapseConfigAutosaveRuns,
  coarseActor,
  confirmedCompletedIds,
  deleteConfirmationMessage,
  dependentLabels,
  editRequiresLoopSupersede,
  flaggedSuggestedNodes,
  moveInOrder,
  partitionByGating,
  orderTargets,
  resumeConfirmationMessage,
  supersedeLoopConfirmationMessage,
  judgmentItemLine,
  judgmentItemLink,
  judgmentRunSummary,
  PULSE_CATEGORIES,
  PULSE_TAXONOMY,
  pulseDisplayOp,
  pulseRowKey,
  reconcileOrder,
  syntheticDaemonDownItem,
  syntheticVersionMismatchItem,
  targetDepStatus,
  targetMarksIncompleteReport,
  tierMeta,
  unmetDependencies,
  withDaemonPresence,
  withVersionMismatch,
  VERSION_MISMATCH_ITEM_ID,
  RELEASE_NOTES_ITEM_ID,
  unseenReleaseVersion,
  withReleaseNotes,
} from "../dashboardModel";
import type { AttentionItem, ChangeRow, JudgmentRunItem, TargetRow } from "../types";

function attn(partial: Partial<AttentionItem>): AttentionItem {
  return {
    id: "x",
    tier: 3,
    type: "flag",
    title: "t",
    deep_link: { kind: "node" },
    created_at: null,
    meta: {},
    ackable: false,
    ...partial,
  };
}

function change(partial: Partial<ChangeRow>): ChangeRow {
  return {
    change_id: 1,
    node_id: null,
    session_id: null,
    turn_id: null,
    node_label_snapshot: null,
    target_kind: "node",
    target_id: null,
    target_label_snapshot: null,
    operation: "update",
    actor: "agent",
    field: null,
    old_value: null,
    new_value: null,
    reason: null,
    created_at: "2026-06-24T00:00:00Z",
    attribution_status: "certain",
    ...partial,
  };
}

function target(partial: Partial<TargetRow>): TargetRow {
  return {
    id: "t1",
    label: "T1",
    type: "essential",
    deliverables: [],
    suggested_stages: [],
    suggested_nodes: [],
    suggested_artifacts: [],
    one_off_instructions: [],
    make_plan_if_none_present: true,
    state: "ready",
    active: false,
    dependencies: [],
    pending_edit: null,
    created_at: "2026-06-24T00:00:00Z",
    last_modified_at: "2026-06-24T00:00:00Z",
    ...partial,
  };
}

// ---- inbox ----

test("tierMeta falls back to FYI for an unknown tier", () => {
  assert.equal(tierMeta(1).label, "Needs attention");
  assert.equal(tierMeta(99).label, tierMeta(4).label);
});

test("the daemon-down item is a stable-id synthetic tier-1 item", () => {
  const item = syntheticDaemonDownItem();
  assert.equal(item.id, DAEMON_DOWN_ITEM_ID);
  assert.equal(item.tier, 1);
  assert.equal(item.ackable, false);
});

test("withDaemonPresence injects the synthetic item only while disconnected", () => {
  const served = [attn({ id: "flag:A", tier: 3 })];
  assert.deepEqual(withDaemonPresence(served, true), served);
  const down = withDaemonPresence(served, false);
  assert.equal(down.length, 2);
  assert.equal(down[0].id, DAEMON_DOWN_ITEM_ID);
});

test("the version-mismatch item stands while the two halves disagree", () => {
  const behind = syntheticVersionMismatchItem({
    status: "update",
    installedVersion: "0.1.11",
    bundledVersion: "0.1.12",
  })!;
  assert.equal(behind.id, VERSION_MISMATCH_ITEM_ID);
  assert.equal(behind.tier, 2);
  assert.equal(behind.type, "version_mismatch");
  // Not ackable: it is a condition, not a notice — it clears when the versions agree.
  assert.equal(behind.ackable, false);
  assert.match(behind.title, /0\.1\.11/, "the row names the backend it is running on");
  assert.match(behind.title, /0\.1\.12/, "and the extension it is running under");

  const ahead = syntheticVersionMismatchItem({
    status: "downgrade",
    installedVersion: "0.1.13",
    bundledVersion: "0.1.12",
  })!;
  assert.equal(ahead.id, VERSION_MISMATCH_ITEM_ID, "one row, either direction");
  assert.equal(ahead.meta.direction, "ahead");
  assert.equal(behind.meta.direction, "behind");
});

test("the version-mismatch item is absent whenever the versions are not in conflict", () => {
  assert.equal(syntheticVersionMismatchItem(undefined), null);
  assert.equal(
    syntheticVersionMismatchItem({
      status: "healthy",
      installedVersion: "0.1.12",
      bundledVersion: "0.1.12",
    }),
    null
  );
  // A fresh or unsupported install has no installed version to compare against.
  assert.equal(syntheticVersionMismatchItem({ status: "fresh", bundledVersion: "0.1.12" }), null);
});

test("withVersionMismatch folds the standing row in ahead of the served list", () => {
  const served = [attn({ id: "flag:A", tier: 3 })];
  assert.deepEqual(
    withVersionMismatch(served, { status: "healthy", installedVersion: "1", bundledVersion: "1" }),
    served
  );
  const stale = withVersionMismatch(served, {
    status: "update",
    installedVersion: "0.1.11",
    bundledVersion: "0.1.12",
  });
  assert.equal(stale.length, 2);
  assert.equal(stale[0].id, VERSION_MISMATCH_ITEM_ID);
});

test("unseenReleaseVersion names the installed version only while healthy and unread", () => {
  const healthy = { status: "healthy", installedVersion: "0.1.12", bundledVersion: "0.1.12" };
  assert.equal(unseenReleaseVersion(undefined, undefined), undefined);
  // A pending upgrade: the shipped notes describe the version not yet installed.
  assert.equal(
    unseenReleaseVersion({ status: "update", installedVersion: "0.1.11", bundledVersion: "0.1.12" }, undefined),
    undefined
  );
  assert.equal(unseenReleaseVersion(healthy, undefined), "0.1.12", "no version recorded: an upgrade from a build predating the record");
  assert.equal(unseenReleaseVersion(healthy, "0.1.11"), "0.1.12");
  assert.equal(unseenReleaseVersion(healthy, "0.1.12"), undefined);
});

test("withReleaseNotes appends an ackable FYI row while a version is unread", () => {
  const served = [attn({ id: "flag:A", tier: 3 })];
  assert.deepEqual(withReleaseNotes(served, undefined), served);
  const nudged = withReleaseNotes(served, "0.1.12");
  assert.equal(nudged.length, 2);
  const row = nudged[1];
  assert.equal(row.id, RELEASE_NOTES_ITEM_ID);
  assert.equal(row.tier, 4);
  assert.equal(row.ackable, true, "the ✕ is how the row is dismissed unread");
  assert.match(row.title, /0\.1\.12/);
  assert.deepEqual(attentionPrimaryAction(row), { label: "Read", kind: "release_notes" });
  assert.equal(attentionTypeIcon(row.type), "✦");
});

test("attentionPrimaryAction picks confirm for completed, navigate otherwise", () => {
  assert.deepEqual(attentionPrimaryAction(attn({ type: "target_completed" })), { label: "Confirm ✓", kind: "confirm" });
  assert.equal(attentionPrimaryAction(attn({ type: "flag" })).kind, "navigate");
  assert.equal(attentionPrimaryAction(attn({ type: "lesson" })).kind, "navigate");
  assert.equal(attentionPrimaryAction(attn({ type: "daemon_down" })).kind, "none");
  // The first-run onboarding nudge has no in-webview action (only dismiss).
  assert.equal(attentionPrimaryAction(attn({ type: "first_run" })).kind, "none");
  // The stale-main-bundle warning has no in-webview action either — the fix is a
  // /clear in the agent chat; the row expands to show its body. Guards against the
  // default "Open"/navigate fall-through (tsc can't catch it — type is string).
  assert.equal(attentionPrimaryAction(attn({ type: "stale_main_bundle" })).kind, "none");
  // A blocking readiness check is tier-1: "Open" (the default fall-through) reads
  // as an FYI on a row that says something must be repaired.
  assert.deepEqual(
    attentionPrimaryAction(attn({ type: "readiness_blocking" })),
    { label: "Resolve", kind: "navigate" }
  );
  // The one action that runs a host command instead of navigating; the verb
  // names the direction setupBackend will prompt for.
  assert.deepEqual(
    attentionPrimaryAction(attn({ type: "version_mismatch", meta: { direction: "behind" } })),
    { label: "Upgrade", kind: "upgrade" }
  );
  assert.deepEqual(
    attentionPrimaryAction(attn({ type: "version_mismatch", meta: { direction: "ahead" } })),
    { label: "Downgrade", kind: "upgrade" }
  );
});

test("attentionTypeIcon maps every item type to a monochrome type glyph", () => {
  // Same glyph vocabulary as the pulse category bar: ◎ targets · ⚑ flags · ✎ guidance.
  for (const type of ["target_draft", "target_blocked", "target_completed"]) {
    assert.equal(attentionTypeIcon(type), "◎");
  }
  assert.equal(attentionTypeIcon("flag"), "⚑");
  assert.equal(attentionTypeIcon("lesson"), "✎");
  assert.equal(attentionTypeIcon("daemon_down"), "⊘");
  assert.equal(attentionTypeIcon("stale_main_bundle"), "↻");
  // Same "stale, refresh" reading as the stale-bundle row.
  assert.equal(attentionTypeIcon("version_mismatch"), "↻");
  assert.equal(attentionTypeIcon("readiness_blocking"), "⊘");
  assert.equal(attentionTypeIcon("something_new"), "ℹ", "unknown types fall back, never blank");
  // Text-presentation glyphs only — an emoji here renders colour on some
  // platforms and breaks the row's monochrome grammar.
  for (const type of ["target_draft", "flag", "lesson", "daemon_down", "stale_main_bundle", "version_mismatch", "readiness_blocking", "x"]) {
    assert.doesNotMatch(attentionTypeIcon(type), /[\u{1F000}-\u{1FAFF}\u{2705}\u{274C}\u{26D4}\u{270B}]/u);
  }
});

test("a refused dispatch uses the target glyph", () => {
  assert.equal(attentionTypeIcon("loop_dispatch"), "◎");
});

test("badgeTier is the lowest (most severe) tier present", () => {
  assert.equal(badgeTier([attn({ tier: 3 }), attn({ tier: 1 }), attn({ tier: 4 })]), 1);
  assert.equal(badgeTier([]), null);
});

// ---- pulse ----

test("changeCategory routes by operation then target_kind", () => {
  assert.equal(changeCategory({ operation: "flag", target_kind: "node" }), "flags");
  assert.equal(changeCategory({ operation: "unflag", target_kind: "node" }), "flags");
  assert.equal(changeCategory({ operation: "annotate", target_kind: "node" }), "annotations");
  assert.equal(changeCategory({ operation: "update", target_kind: "target" }), "targets");
  assert.equal(changeCategory({ operation: "create", target_kind: "paper" }), "literature");
  assert.equal(changeCategory({ operation: "create", target_kind: "node" }), "nodes");
  assert.equal(changeCategory({ operation: "whatever", target_kind: "mystery" }), "system");
});

test("coarseActor collapses to the three filter buckets", () => {
  assert.equal(coarseActor("human"), "human");
  assert.equal(coarseActor("agent"), "agent");
  assert.equal(coarseActor("system"), "system");
  assert.equal(coarseActor("curator"), "system");
  assert.equal(coarseActor(null), "system");
});

test("attributionCue sharpens from unattributed to certain", () => {
  assert.equal(attributionCue("certain").cue, "");
  assert.equal(attributionCue("probable").cue, "~");
  assert.equal(attributionCue("unattributed").cue, "…");
  assert.equal(attributionCue(undefined).cue, "…");
});

test("changeSummary is a verb + entity with no diff", () => {
  // node labels are humanized for display (THIS_STYLE_TEXT → "This style text")
  assert.equal(changeSummary(change({ operation: "create", node_label_snapshot: "FIELD_STRENGTH" })), "created «Field strength»");
  assert.equal(
    changeSummary(change({ operation: "flag", node_label_snapshot: "Energy", new_value: "units off" })),
    "flagged «Energy»: units off"
  );
  assert.equal(
    changeSummary(change({ operation: "update", node_label_snapshot: "Energy", field: "description" })),
    "updated «Energy» (description)"
  );
  // a lifecycle edge reads as a transition arrow; target labels are prose, kept verbatim
  assert.equal(
    changeSummary(change({ target_kind: "target", target_label_snapshot: "Prove the Ward identity", field: "state", new_value: "inflight" })),
    "«Prove the Ward identity» → inflight"
  );
  // a collapsed multi-field edit lists the fields inline
  assert.equal(
    changeSummary(change({ operation: "update", node_label_snapshot: "Energy", updated_fields: ["content", "description"] })),
    "updated «Energy» (content, description)"
  );
  // system bookkeeping ops read as plain verbs, never raw snake_case op names
  assert.equal(
    changeSummary(change({ operation: "carry_origin_report", node_label_snapshot: "Energy" })),
    "recorded origin for «Energy»"
  );
  assert.equal(
    changeSummary(change({ operation: "reflag", node_label_snapshot: "Energy", new_value: "upstream flagged: BASE" })),
    "«Energy» still flagged: upstream flagged: BASE"
  );
  // a cascade row names its trigger and counts the members it lists
  assert.equal(
    changeSummary(change({
      operation: "flag_cascade",
      node_label_snapshot: "Energy",
      new_value: JSON.stringify({ stamped: [{ uid: "node-1", label: "A" }, { uid: "node-2", label: "B" }] }),
    })),
    "assigned inherited flags to 2 from «Energy»"
  );
  assert.equal(
    changeSummary(change({
      operation: "unflag_cascade",
      node_label_snapshot: "Energy",
      new_value: JSON.stringify({ cleared: [{ uid: "node-1", label: "A" }], repointed: [] }),
    })),
    "cleared inherited flags on 1 from «Energy»"
  );
  assert.equal(
    changeSummary(change({ operation: "clear_review_pass", node_label_snapshot: "Energy" })),
    "review pass cleared on «Energy»"
  );
  assert.equal(
    changeSummary(change({ operation: "resolve_draft", node_label_snapshot: "TMP_PROOF", new_value: "abandoned" })),
    "abandoned draft «Tmp proof»"
  );
  // A target delete takes its abandoned Stages with it: the handle row and the
  // companion row that named the products its resolution rows recorded. The
  // label is the `draft:` handle, which the pulse humanizes as it does on every
  // other node-kind row.
  assert.equal(
    changeSummary(change({
      operation: "delete_stage",
      node_label_snapshot: "draft:TMP_PROOF",
      field: "draft_handles",
      old_value: "abandoned",
    })),
    "removed Stage «Draft:tmp proof»"
  );
  assert.equal(
    changeSummary(change({
      operation: "delete_stage",
      node_label_snapshot: "draft:TMP_PROOF",
      field: "draft_resolution_targets",
      old_value: JSON.stringify([{ label: "ENERGY", uid: "node-1" }]),
    })),
    "removed the product records of «Draft:tmp proof»"
  );
  assert.equal(
    changeSummary(change({ operation: "stage_pending_edit", target_kind: "target", target_label_snapshot: "Prove the Ward identity" })),
    "staged an edit to «Prove the Ward identity»"
  );
  assert.equal(
    changeSummary(change({ operation: "paper_register", target_kind: "paper", target_label_snapshot: "2512.21255" })),
    "added paper «2512.21255»"
  );
});

test("changeSummary counts a cascade's members by kind", () => {
  const cascade = (operation: string, payload: unknown) =>
    changeSummary(change({ operation, node_label_snapshot: "Energy", new_value: JSON.stringify(payload) }));
  const member = (label: string) => ({ uid: `node-${label}`, label });
  assert.equal(
    cascade("unflag_cascade", { cleared: [member("A"), member("B")], repointed: [] }),
    "cleared inherited flags on 2 from «Energy»"
  );
  assert.equal(
    cascade("unflag_cascade", { cleared: [], repointed: [member("C"), member("E")] }),
    "changed inherited flag sources on 2 from «Energy»"
  );
  assert.equal(
    cascade("unflag_cascade", { cleared: [member("A")], repointed: [member("C"), member("E")] }),
    "cleared inherited flags on 1 and changed sources on 2 from «Energy»"
  );
  // a stamp row counts its own list, whatever else the payload holds
  assert.equal(
    cascade("flag_cascade", { stamped: [member("A")], repointed: [member("C")] }),
    "assigned inherited flags to 1 from «Energy»"
  );
  // a payload that cannot be read names no count
  for (const operation of ["flag_cascade", "unflag_cascade"]) {
    assert.equal(
      changeSummary(change({ operation, node_label_snapshot: "Energy", new_value: "not json" })),
      operation === "flag_cascade" ? "changed inherited flags from «Energy»" : "cleared inherited flags from «Energy»"
    );
  }
});

test("expanded overlay rows name their snapshotted sources", () => {
  const cascade = (operation: string, payload: unknown) =>
    changeSummary(change({ operation, node_label_snapshot: "EDGE_EDIT", new_value: JSON.stringify(payload) }));
  const stamped = { uid: "node-A", label: "A", source_label: "TIP" };
  assert.equal(
    cascade("flag_cascade", { cause: "dependency", stamped: [stamped] }),
    "assigned inherited flags to 1 from «TIP»",
  );
  assert.equal(
    cascade("flag_cascade", { cause: "dependency", stamped: [stamped, { uid: "node-B", source_label: "OTHER" }] }),
    "assigned inherited flags to 2",
  );
  assert.equal(
    cascade("unflag_cascade", {
      cause: "clear", cleared: [{ uid: "node-C", old_source_label: "OLD" }], repointed: [stamped],
    }),
    "cleared inherited flags on 1 from «OLD» and changed sources on 1 to «TIP»",
  );
});

test("the migration overlay row accounts for gains, releases and source changes together", () => {
  const row = change({
    operation: "flag_cascade",
    new_value: JSON.stringify({
      cause: "migration", stamped: [{ uid: "node-A" }],
      cleared: [{ uid: "node-B" }], repointed: [{ uid: "node-C" }],
    }),
  });
  assert.equal(changeSummary(row), "updated inherited flags on 3 nodes during schema migration");
});

test("changeSummary says a product joined its Stage, with the handle as the row stores it", () => {
  assert.equal(
    changeSummary(change({
      operation: "join_stage",
      node_label_snapshot: "REPLACEMENT",
      target_label_snapshot: "REPLACEMENT",
      field: "draft_handle",
      new_value: "draft:S_CHANNEL",
    })),
    "added «REPLACEMENT» to Stage «draft:S_CHANNEL»"
  );
  // a row with no handle reads the default line
  assert.equal(
    changeSummary(change({
      operation: "join_stage",
      node_label_snapshot: "REPLACEMENT",
      target_label_snapshot: "REPLACEMENT",
      field: "draft_handle",
      new_value: null,
    })),
    "join_stage «REPLACEMENT»"
  );
});

test("cascadeSummary anchors on the source node, verb by kind, with the count", () => {
  assert.equal(
    cascadeSummary(change({ operation: "cascade", node_label_snapshot: "Energy", cascade_kind: "flag", cascade_affected: ["A", "B"], cascade_affected_count: 2 })),
    "«Energy» flagged → 2 downstream affected"
  );
  assert.equal(
    cascadeSummary(change({ operation: "cascade", node_label_snapshot: "Energy", cascade_kind: "modify", cascade_affected_count: 1 })),
    "«Energy» modified → 1 downstream affected"
  );
  // a since-deleted source (null anchor) reads generically
  assert.equal(
    cascadeSummary(change({ operation: "cascade", node_label_snapshot: null, cascade_kind: "delete", cascade_affected_count: 3 })),
    "upstream deleted → 3 downstream affected"
  );
  // a prenode's 1:N production (#99) reads "N nodes produced from prenode «X»";
  // the raw node label is humanized for display
  assert.equal(
    cascadeSummary(change({ operation: "cascade", node_label_snapshot: "TMP_PROOF", cascade_kind: "produce", cascade_affected_count: 2 })),
    "2 nodes produced from prenode «Tmp proof»"
  );
  // a promotion cascade — reviewing «A» auto-verified downstream
  assert.equal(
    cascadeSummary(change({ operation: "cascade", node_label_snapshot: "A", cascade_kind: "verify", cascade_affected_count: 2 })),
    "«A» → 2 downstream verified"
  );
  // clearing a flag tip cascades unflags (+ promotions) to the subtree
  assert.equal(
    cascadeSummary(change({ operation: "cascade", node_label_snapshot: "A", cascade_kind: "unflag", cascade_affected_count: 3 })),
    "«A» flag cleared → 3 downstream affected"
  );
  // an unlock whose own closure broke demotes the dependents that rested on it.
  // Nothing is flagged, so this must not fall through to the "flagged" verb.
  assert.equal(
    cascadeSummary(change({ operation: "cascade", node_label_snapshot: "A", cascade_kind: "unverify", cascade_affected_count: 2 })),
    "«A» unverified → 2 downstream affected"
  );
  assert.equal(
    cascadeSummary(change({ operation: "cascade", node_label_snapshot: null, cascade_kind: "unverify", cascade_affected_count: 2 })),
    "upstream unverified → 2 downstream affected"
  );
});

test("the pulse taxonomy is the full vocabulary, not just what's on screen", () => {
  // The popover renders PULSE_TAXONOMY in full — every category present, each
  // with its operation buckets — regardless of the current feed.
  const cats = PULSE_TAXONOMY.map((g) => g.category);
  for (const c of ["nodes", "flags", "targets", "annotations", "literature", "system"]) {
    assert.ok(cats.includes(c), `taxonomy missing category ${c}`);
  }
  const targets = PULSE_TAXONOMY.find((g) => g.category === "targets")!;
  assert.ok(targets.ops.some((o) => o.op === "transition"));
});

test("pulseDisplayOp buckets transitions, verifies, and unknowns", () => {
  assert.equal(pulseDisplayOp(change({ field: "state", new_value: "inflight" })), "transition");
  assert.equal(pulseDisplayOp(change({ operation: "verified" })), "verify");
  assert.equal(pulseDisplayOp(change({ operation: "flag_cascade" })), "flag");
  assert.equal(pulseDisplayOp(change({ operation: "unflag_cascade" })), "unflag");
  assert.equal(pulseRowKey(change({ operation: "flag_cascade" })), "flags:flag");
  assert.equal(pulseRowKey(change({ operation: "unflag_cascade" })), "flags:unflag");
  assert.equal(pulseDisplayOp(change({ operation: "review_pass" })), "verify");
  assert.equal(pulseDisplayOp(change({ operation: "flag" })), "flag");
  assert.equal(pulseDisplayOp(change({ operation: "create" })), "create");
  assert.equal(pulseDisplayOp(change({ operation: "judge_prenode" })), "judge");
});

test("pulseRowKey composes category:bucket so kinds never collide", () => {
  assert.equal(pulseRowKey(change({ operation: "create", target_kind: "node" })), "nodes:create");
  assert.equal(pulseRowKey(change({ operation: "create", target_kind: "target" })), "targets:create");
  assert.equal(
    pulseRowKey(change({ operation: "ready_to_queued", field: "state", target_kind: "target" })),
    "targets:transition"
  );
});

test("categoryVisible honours solo then the hidden mask", () => {
  assert.equal(categoryVisible("flags", {}, null), true);
  assert.equal(categoryVisible("flags", { flags: true }, null), false);
  assert.equal(categoryVisible("flags", {}, "nodes"), false);
  assert.equal(categoryVisible("nodes", {}, "nodes"), true);
  // solo overrides the hidden mask
  assert.equal(categoryVisible("nodes", { nodes: true }, "nodes"), true);
});

// ---- board ----

test("reconcileOrder keeps saved order, appends new ids, drops missing", () => {
  assert.deepEqual(reconcileOrder(["b", "a"], ["a", "b", "c"]), ["b", "a", "c"]);
  assert.deepEqual(reconcileOrder(["x", "a"], ["a", "b"]), ["a", "b"]);
  assert.deepEqual(reconcileOrder([], ["a", "b"]), ["a", "b"]);
});

test("orderTargets follows the id order then trails unlisted rows", () => {
  const rows = [target({ id: "a" }), target({ id: "b" }), target({ id: "c" })];
  assert.deepEqual(orderTargets(rows, ["c", "a"]).map((r) => r.id), ["c", "a", "b"]);
});

test("partitionByGating floats ungated targets, keeps relative order per group", () => {
  const cards = [
    { id: "gated1", unmetCount: 2 },
    { id: "open1", unmetCount: 0 },
    { id: "gated2", unmetCount: 1 },
    { id: "open2", unmetCount: 0 },
  ];
  assert.deepEqual(
    partitionByGating(cards).map((c) => c.id),
    ["open1", "open2", "gated1", "gated2"],
  );
});

test("moveInOrder relocates a dragged id before/after a target", () => {
  assert.deepEqual(moveInOrder(["a", "b", "c"], "a", "c", "after"), ["b", "c", "a"]);
  assert.deepEqual(moveInOrder(["a", "b", "c"], "c", "a", "before"), ["c", "a", "b"]);
  assert.deepEqual(moveInOrder(["a", "b", "c"], "a", "a", "before"), ["a", "b", "c"]);
  assert.deepEqual(moveInOrder(["a", "b", "c"], "a", "z", "before"), ["a", "b", "c"]);
});

test("targetDepStatus / unmetDependencies resolve advisory deps by label", () => {
  const byLabel = new Map([
    ["Dep done", target({ id: "d1", label: "Dep done", state: "completed" })],
    ["Dep open", target({ id: "d2", label: "Dep open", state: "ready" })],
  ]);
  const row = target({ id: "t", dependencies: ["Dep done", "Dep open", "ghost"] });
  const status = targetDepStatus(row, byLabel);
  assert.equal(status.length, 3);
  assert.equal(status[0].complete, true);
  assert.equal(status[2].known, false);
  assert.deepEqual(unmetDependencies(row, byLabel).map((d) => d.label), ["Dep open", "ghost"]);
});

test("dependentLabels finds targets depending on a target, matched by label key", () => {
  const a = target({ id: "a", label: "Target A" });
  const all = [
    a,
    target({ id: "b", label: "Target B", dependencies: ["target a"] }), // case-insensitive
    target({ id: "c", label: "Target C", dependencies: ["Other", "TARGET A"] }),
    target({ id: "d", label: "Target D", dependencies: ["Other"] }), // unrelated
  ];
  assert.deepEqual(dependentLabels(a, all), ["Target B", "Target C"]);
  // A target nobody depends on.
  assert.deepEqual(dependentLabels(target({ id: "z", label: "Lonely" }), all), []);
});

test("deleteConfirmationMessage warns about dependents only when present", () => {
  assert.equal(
    deleteConfirmationMessage("Target A", []),
    'Delete target "Target A"? This cannot be undone.',
  );
  const one = deleteConfirmationMessage("Target A", ["Target B"]);
  assert.match(one, /1 other target depends on it/);
  assert.match(one, /“Target B”/);
  assert.match(one, /drop that dependency from it\./);
  const many = deleteConfirmationMessage("Target A", ["Target B", "Target C"]);
  assert.match(many, /2 other targets depend on it/);
  assert.match(many, /drop that dependency from them\./);
});

test("deleteConfirmationMessage names the husks and Stages the delete removes", () => {
  // The route's dry-run inventory, so the user confirms against exactly what
  // the delete then takes.
  const message = deleteConfirmationMessage("Target A", [], {
    husks: [
      { label: "draft:AREA_LAW", uid: "node-1" },
      { label: "draft:ENTROPY", uid: "node-2" },
    ],
    stages: [
      {
        draft_handle: "draft:AREA_LAW",
        uid: "stage-1",
        resolution_state: "resolved",
        products: [{ label: "HORIZON_AREA", uid: "node-9" }],
      },
      {
        draft_handle: "draft:ENTROPY",
        uid: "stage-2",
        resolution_state: "abandoned",
        products: [],
      },
    ],
  });
  assert.match(message, /^Delete target "Target A"\? This cannot be undone\./);
  assert.match(message, /It also removes 2 abandoned Stages \(“draft:AREA_LAW”, “draft:ENTROPY”\)/);
  assert.match(message, /2 prenode husks/);
  assert.match(message, /the record of 1 resolved product\./);
});

test("deleteConfirmationMessage keeps its one-line form when nothing rides along", () => {
  // A target that carried no work, and a client that has no inventory to show.
  assert.equal(
    deleteConfirmationMessage("Target A", [], { husks: [], stages: [] }),
    'Delete target "Target A"? This cannot be undone.',
  );
  assert.equal(
    deleteConfirmationMessage("Target A", []),
    'Delete target "Target A"? This cannot be undone.',
  );
  const one = deleteConfirmationMessage("Target A", [], {
    husks: [{ label: "draft:AREA_LAW", uid: "node-1" }],
    stages: [
      {
        draft_handle: "draft:AREA_LAW",
        uid: "stage-1",
        resolution_state: "abandoned",
        products: [],
      },
    ],
  });
  assert.match(one, /1 abandoned Stage \(“draft:AREA_LAW”\) and 1 prenode husk\./);
});

test("flaggedSuggestedNodes intersects suggested_nodes with the flagged set", () => {
  const row = target({ suggested_nodes: ["ENERGY", "MOMENTUM", "SPIN"] });
  // only the intersection, in suggested_nodes order
  assert.deepEqual(flaggedSuggestedNodes(row, new Set(["MOMENTUM", "CHARGE"])), ["MOMENTUM"]);
  // nothing flagged → empty (the warning never fires)
  assert.deepEqual(flaggedSuggestedNodes(row, new Set(["CHARGE"])), []);
  // all flagged → all, still in suggested_nodes order
  assert.deepEqual(
    flaggedSuggestedNodes(row, new Set(["SPIN", "ENERGY", "MOMENTUM"])),
    ["ENERGY", "MOMENTUM", "SPIN"]
  );
});

test("confirmedCompletedIds = completed targets whose inbox gate is gone", () => {
  const targets = [
    target({ id: "c1", state: "completed" }),
    target({ id: "c2", state: "completed" }),
    target({ id: "r1", state: "ready" }),
  ];
  // only c1 still has a live confirm-done gate → c2 is signed off (Done)
  const items = [attn({ id: "target_completed:c1", type: "target_completed", deep_link: { kind: "target", target_id: "c1" } })];
  const confirmed = confirmedCompletedIds(targets, items);
  assert.equal(confirmed.has("c2"), true);
  assert.equal(confirmed.has("c1"), false);
  assert.equal(confirmed.has("r1"), false);
});

test("readinessLinkDestination splits the kind:'readiness' families", () => {
  // The collision item resolves on the attribution panel: releasing a stale
  // task claim and asserting serial dispatch both live there.
  assert.equal(
    readinessLinkDestination("idless_brief_overlap", "hook_approval"),
    "attribution",
  );
  // The firing blocker shares both check ids with it and routes the same way;
  // its own remedy is written in the assistant's settings, outside the editor,
  // so its primary action is a recheck rather than a link.
  assert.equal(
    readinessLinkDestination("codex_hook_not_firing", "hook_approval"),
    "attribution",
  );
  assert.equal(
    readinessLinkDestination("codex_hook_not_firing", "hook_trust"),
    "attribution",
  );
  // A blocking provider check opens the Readiness list on that check.
  assert.equal(readinessLinkDestination("readiness_blocking", "mcp_routing"), "readiness-list");
  // An item that carries no check_id (older payload, or a check the daemon could
  // not name) keeps the pre-existing destination rather than guessing.
  assert.equal(readinessLinkDestination("idless_brief_overlap", undefined), "attribution");
  assert.equal(readinessLinkDestination("idless_brief_overlap", ""), "attribution");
});

test("the hooks blocker asks again rather than pretending to navigate", () => {
  // Its remedy is a write only the assistant can make, so there is nowhere in
  // this editor for a "Open" to lead.
  const action = attentionPrimaryAction({
    id: "codex_hook_not_firing",
    type: "codex_hook_not_firing",
    tier: 1,
    title: "Approve the OpenPhysics hooks in Codex",
    deep_link: { kind: "readiness", check_id: "hook_trust" },
    created_at: null,
    meta: {},
    ackable: false,
  });
  assert.deepEqual(action, { label: "Recheck", kind: "recheck" });
});


test("pending-edit items get an explicit Review action, not the FYI default", () => {
  // Both gate a write behind the user. Without an explicit case they fall
  // through to `{label: "Open"}`, which reads as an FYI on a row that is not one
  // — the defect class the readiness-item post-mortem documents.
  assert.deepEqual(attentionPrimaryAction({ type: "config_pending_edit" } as AttentionItem), {
    label: "Review",
    kind: "navigate",
  });
  assert.deepEqual(attentionPrimaryAction({ type: "target_pending_edit" } as AttentionItem), {
    label: "Review",
    kind: "navigate",
  });
});

/** The digest item the daemon serves once an agent's config write is applied. */
function configApplied(): AttentionItem {
  return {
    id: "config_agent_applied:2",
    tier: 4,
    type: "config_agent_applied",
    title: "An agent changed 2 settings",
    body: "summaries.pending_closure_display_cap, review.repair_mode",
    deep_link: { kind: "settings" },
    created_at: "2026-01-01T00:00:00Z",
    ackable: true,
    meta: { paths: ["summaries.pending_closure_display_cap", "review.repair_mode"], change_count: 2 },
  } as AttentionItem;
}

test("an applied-config digest reads as an ackable FYI that opens Settings", () => {
  const item = configApplied();
  assert.equal(attentionTypeIcon(item.type), "⚙", "the pulse bar's System glyph, not the ℹ default");
  assert.doesNotMatch(attentionTypeIcon(item.type), /[\u{1F000}-\u{1FAFF}]/u);
  // Navigate (not confirm) plus ackable is exactly what makes the row render the
  // dismiss ✕: `inboxRowHtml` gates it on `ackable && primaryKind !== 'confirm'`.
  const action = attentionPrimaryAction(item);
  assert.deepEqual(action, { label: "Review", kind: "navigate" });
  assert.equal(item.ackable, true);
  assert.notEqual(action.kind, "confirm");
  // Nothing is staged, so the row grows no Accept / Reject.
  assert.equal(attentionInlineResolve(item), false);
});

test("only the staged config item settles from the row itself", () => {
  assert.equal(attentionInlineResolve(attn({ type: "config_pending_edit" })), true);
  // A staged *target* edit is accepted on its card, where the fields are shown.
  assert.equal(attentionInlineResolve(attn({ type: "target_pending_edit" })), false);
  assert.equal(attentionInlineResolve(attn({ type: "flag" })), false);
});

test("the staged-setting resolver is the only production caller of resolvePendingConfigEdit", () => {
  const src = path.join(process.cwd(), "src");
  const callers = fs.readdirSync(src, { encoding: "utf8", recursive: true })
    .filter(file => file.endsWith(".ts") && file !== "backendClient.ts" && !file.startsWith(`test${path.sep}`))
    .filter(file => /\bresolvePendingConfigEdit\s*\(/.test(fs.readFileSync(path.join(src, file), "utf8")));

  assert.deepEqual(callers, [path.join("panels", "stagedSettingResolve.ts")]);
});

// ---- inbox body: skill invocations as copyable chips ----

test("skillTokenSegments splits a body on skill invocations, punctuation excluded", () => {
  assert.deepEqual(skillTokenSegments("Run $openphysics-assistant, then $openphysics_2 ends."), [
    { text: "Run ", token: false },
    { text: "$openphysics-assistant", token: true },
    { text: ", then ", token: false },
    { text: "$openphysics_2", token: true },
    { text: " ends.", token: false },
  ]);
  // Inline TeX in a physics body is prose, not an invocation: only the
  // product-prefixed tokens chip.
  assert.deepEqual(skillTokenSegments("the coupling $K_3$ runs"), [
    { text: "the coupling $K_3$ runs", token: false },
  ]);
  // A token flush against the start and end of the body keeps no empty runs.
  assert.deepEqual(skillTokenSegments("$openphysics-orchestrator"), [
    { text: "$openphysics-orchestrator", token: true },
  ]);
});

test("skillTokenSegments leaves a body with no invocation as one plain run", () => {
  assert.deepEqual(skillTokenSegments("Nothing to copy here."), [
    { text: "Nothing to copy here.", token: false },
  ]);
  assert.deepEqual(skillTokenSegments(""), []);
  assert.deepEqual(skillTokenSegments(null), []);
  // A bare `$` and a `$` before punctuation are prose, not invocations.
  assert.deepEqual(skillTokenSegments("costs $ and $-signs"), [
    { text: "costs $ and $-signs", token: false },
  ]);
});

test("handCompleteConfirmationMessage names the target and what completing forecloses", () => {
  const text = handCompleteConfirmationMessage("Derive the propagator");
  assert.equal(
    text,
    'Mark "Derive the propagator" completed? No more work will be done on this target.'
  );
});

test("acceptBlockedConfirmationMessage names the target and contrasts accept with a revising edit", () => {
  const text = acceptBlockedConfirmationMessage("Derive the propagator");
  assert.match(text, /Derive the propagator/);
  // The whole point of the affordance is that it does NOT bump the revision the
  // way a plan-changing edit does; the confirm must say so or the user cannot
  // choose between the exits the blocked-target attention item offers.
  assert.match(text, /plan-changing edit/);
  assert.match(text, /revision/);
  // The retired Reopen must not survive in the copy.
  assert.doesNotMatch(text, /Reopen/);
});


// --- editing a target whose dispatch is still live -------------------------

test("editRequiresLoopSupersede fires only for the superseding fields on a live dispatch", () => {
  for (const field of ["deliverables", "suggested_stages", "one_off_instructions"]) {
    assert.equal(
      editRequiresLoopSupersede("inflight", field),
      true,
      `${field} on inflight must stop the dispatch first`,
    );
  }
  // Priority/hint fields adjust ordering rather than the produced work, so
  // the store applies them in place — no bump, nothing to supersede.
  for (const field of ["label", "type", "suggested_nodes", "suggested_artifacts", "dependencies", "make_plan_if_none_present"]) {
    assert.equal(editRequiresLoopSupersede("inflight", field), false, `${field} on inflight`);
  }
});

test("editRequiresLoopSupersede leaves every other target state alone", () => {
  // `queued` is derived off `active`, not off a dispatch: with no open brief
  // the store takes the edit directly, and with one it refuses at the card.
  // `blocked`/`completed` stage an agent edit and apply a human one; `draft`
  // and `ready` have no dispatch to stop.
  for (const state of ["draft", "ready", "queued", "blocked", "completed", undefined]) {
    assert.equal(editRequiresLoopSupersede(state, "deliverables"), false, String(state));
  }
});

test("supersedeLoopConfirmationMessage names the target, the loss, and the way out", () => {
  const text = supersedeLoopConfirmationMessage("Derive the propagator", "inflight");
  assert.match(text, /Derive the propagator/);
  // The action stops the loop and costs the running subagent's unreported work
  // — the user cannot weigh the trade if the prompt does not say so.
  assert.match(text, /stops the loop and applies your edit/);
  assert.match(text, /fresh revision/);
  assert.match(text, /lost/);
  // And the alternative, since cancelling is the other outcome.
  assert.match(text, /cancel and wait/);
  // Prior-revision artifacts are superseded, not deleted.
  assert.match(text, /preserved as history/);
  assert.doesNotMatch(text, /reopens the target/);
});

test("supersedeLoopConfirmationMessage distinguishes queued from inflight", () => {
  // Nothing is running yet on a queued target, so the prompt must not claim a
  // subagent is mid-work.
  const queued = supersedeLoopConfirmationMessage("T", "queued");
  assert.match(queued, /queued for dispatch/);
  assert.doesNotMatch(queued, /A subagent is working/);
  assert.match(supersedeLoopConfirmationMessage("T", "inflight"), /A subagent is working/);
});

test("resumeConfirmationMessage points at the edit, not a reopen", () => {
  const text = resumeConfirmationMessage("Derive the propagator");
  assert.match(text, /Derive the propagator/);
  assert.match(text, /Edit the target instead when the plan itself has to change/);
  assert.match(text, /re-readies the target/);
  assert.doesNotMatch(text, /Reopen/);
});

test("config autosave runs collapse to the newest row with the oldest old_value", () => {
  const row = (id: number, at: string, oldV: string, newV: string, over: Partial<ChangeRow> = {}): ChangeRow => ({
    change_id: id, node_id: null, session_id: null, turn_id: null,
    node_label_snapshot: null, target_kind: "config", target_id: "conventions",
    target_label_snapshot: "conventions", operation: "update", actor: "human",
    field: "conventions", old_value: oldV, new_value: newV, reason: null,
    created_at: at, attribution_status: "unattributed", ...over,
  });
  // Served newest-first, log-adjacent.
  const rows = [
    row(12, "2026-08-28T22:48:31Z", "b", "c"),
    row(11, "2026-08-28T22:48:28Z", "a", "b"),
    row(10, "2026-08-28T22:48:23Z", "", "a"),
  ];
  const [folded] = collapseConfigAutosaveRuns(rows);
  assert.equal(collapseConfigAutosaveRuns(rows).length, 1);
  assert.equal(folded.change_id, 12);
  assert.equal(folded.new_value, "c");
  assert.equal(folded.old_value, "");
  assert.equal(folded.config_run_count, 3);
  assert.equal(folded.config_run_started_at, "2026-08-28T22:48:23Z");
  assert.equal(changeSummary(folded), "updated «conventions» (conventions) ×3");
  // A single row renders without a suffix.
  assert.equal(changeSummary(rows[2]), "updated «conventions» (conventions)");

  // Any row in between breaks the run.
  const interleaved = [
    rows[0],
    { ...rows[1], target_kind: "node", target_id: null, node_label_snapshot: "A_NODE", operation: "update" },
    rows[2],
  ] as ChangeRow[];
  assert.equal(collapseConfigAutosaveRuns(interleaved).length, 3);

  // A different actor or path breaks the run.
  assert.equal(collapseConfigAutosaveRuns([rows[0], { ...rows[1], actor: "agent" }, rows[2]]).length, 3);
  assert.equal(
    collapseConfigAutosaveRuns([rows[0], { ...rows[1], target_id: "research_question" }, rows[2]]).length,
    3,
  );

  // A gap past the window breaks the run.
  const gapped = [rows[0], { ...rows[1], created_at: "2026-08-28T20:00:00Z" }];
  assert.equal(collapseConfigAutosaveRuns(gapped).length, 2);
});

test("config autosave runs fold on equal timestamps and stop at a malformed one", () => {
  const row = (id: number, at: string, oldV: string, newV: string): ChangeRow => ({
    change_id: id, node_id: null, session_id: null, turn_id: null,
    node_label_snapshot: null, target_kind: "config", target_id: "conventions",
    target_label_snapshot: "conventions", operation: "update", actor: "human",
    field: "conventions", old_value: oldV, new_value: newV, reason: null,
    created_at: at, attribution_status: "unattributed",
  });

  // Two autosaves stamped the same second are still one run: the gap is zero,
  // which is inside the window, not outside it. A stricter comparison would
  // split every same-second burst — the shape autosave actually produces.
  const sameSecond = [
    row(12, "2026-08-28T22:48:31Z", "b", "c"),
    row(11, "2026-08-28T22:48:31Z", "a", "b"),
    row(10, "2026-08-28T22:48:31Z", "", "a"),
  ];
  const [folded] = collapseConfigAutosaveRuns(sameSecond);
  assert.equal(collapseConfigAutosaveRuns(sameSecond).length, 1);
  assert.equal(folded.change_id, 12);
  assert.equal(folded.old_value, "");
  assert.equal(folded.config_run_count, 3);
  assert.equal(folded.config_run_started_at, "2026-08-28T22:48:31Z");

  // An unparseable timestamp is not a fold: a run is bounded by a gap it can
  // measure, so an immeasurable one ends it and both rows render.
  const malformed = [
    row(12, "2026-08-28T22:48:31Z", "b", "c"),
    row(11, "not a timestamp", "a", "b"),
  ];
  assert.equal(collapseConfigAutosaveRuns(malformed).length, 2);

  // Either side of the comparison: a malformed head is served on its own too.
  const malformedHead = [
    row(12, "not a timestamp", "b", "c"),
    row(11, "2026-08-28T22:48:28Z", "a", "b"),
  ];
  assert.equal(collapseConfigAutosaveRuns(malformedHead).length, 2);

  // Out-of-order rows (a negative gap) are not a run either — the fold assumes
  // newest-first, and folding across a reversal would misreport old_value.
  const reversed = [
    row(11, "2026-08-28T22:48:28Z", "a", "b"),
    row(12, "2026-08-28T22:48:31Z", "b", "c"),
  ];
  assert.equal(collapseConfigAutosaveRuns(reversed).length, 2);
});

// ---- the checkpoint arrival item's link ----------------------------------------

/** An arrival item as the daemon serves it (`daemon-api-contract.md` GET /attention). */
function arrivalItem(meta: Record<string, unknown>, originId = "origin-3f9c1a7b04e2d856") {
  return {
    deep_link: { kind: "sharing", origin_id: originId },
    meta: { origin_id: originId, collaborator_name: "Ada", ...meta },
  };
}

test("an arrival item opens the sharing panel on its origin with the checkpoints it lists", () => {
  const item = arrivalItem({
    checkpoints: [
      { checkpoint_id: "a".repeat(64), created_at: "2026-09-27T10:30:00Z" },
      { checkpoint_id: "b".repeat(64), created_at: "2026-09-27T10:40:00Z" },
    ],
  });
  assert.deepEqual(sharingLinkFocus(item), {
    originId: "origin-3f9c1a7b04e2d856",
    checkpoints: ["a".repeat(64), "b".repeat(64)],
  });
});

test("a sharing link whose item lists no checkpoints still opens its origin", () => {
  assert.deepEqual(sharingLinkFocus(arrivalItem({})), {
    originId: "origin-3f9c1a7b04e2d856",
    checkpoints: [],
  });
  assert.deepEqual(
    sharingLinkFocus(arrivalItem({ checkpoints: [{ created_at: "x" }, null, "c".repeat(64)] })),
    { originId: "origin-3f9c1a7b04e2d856", checkpoints: [] },
    "only a listed checkpoint's own id is carried"
  );
});

test("a link that is not a sharing link, or names no origin, opens no sharing panel", () => {
  assert.equal(sharingLinkFocus({ deep_link: { kind: "target", target_id: "t1" }, meta: {} }), undefined);
  assert.equal(sharingLinkFocus({ deep_link: { kind: "sharing" }, meta: {} }), undefined);
  assert.equal(sharingLinkFocus({ deep_link: { kind: "sharing", origin_id: "" }, meta: {} }), undefined);
});

test("editRequiresLoopSupersede follows the served dispatch_in_motion fact over the state", () => {
  // The store refuses a content edit while an open current-revision brief
  // stands, not while the state reads `inflight`: a round whose reports are
  // all in is `inflight` with nothing running and takes the edit. The row
  // carries that fact; the state is only the fallback for a row without it.
  assert.equal(editRequiresLoopSupersede("inflight", "deliverables", false), false);
  assert.equal(editRequiresLoopSupersede("inflight", "deliverables", true), true);
  assert.equal(editRequiresLoopSupersede("queued", "deliverables", true), true);
  assert.equal(editRequiresLoopSupersede("queued", "deliverables", false), false);
  assert.equal(editRequiresLoopSupersede("inflight", "deliverables", undefined), true);
  // A non-superseding field never intercepts, whatever the fact says.
  assert.equal(editRequiresLoopSupersede("inflight", "suggested_nodes", true), false);
});

// ---- pulse: judgments ----

function judged(partial: Partial<JudgmentRunItem>): JudgmentRunItem {
  return {
    kind: "node",
    label: "X",
    ref: "X",
    verdict: "NOISSUE",
    effect: "recorded",
    cleared_flag: false,
    ...partial,
  };
}

function judgmentRun(items: JudgmentRunItem[], partial: Partial<ChangeRow> = {}): ChangeRow {
  return change({
    operation: "judgment_run",
    run_session: "sess-r",
    run_items: items,
    run_verified_downstream: 0,
    ...partial,
  });
}

function loneJudgment(item: Partial<JudgmentRunItem>, downstream = 0): ChangeRow {
  return judgmentRun([judged(item)], { run_session: null, run_verified_downstream: downstream });
}

function times<T>(n: number, make: (index: number) => T): T[] {
  return Array.from({ length: n }, (_, index) => make(index));
}

test("a run's line counts the nodes it judged and their verdicts, the least severe first", () => {
  assert.equal(judgmentRunSummary(judgmentRun([judged({})])), "judged 1 node: 1 NOISSUE");
  assert.equal(
    judgmentRunSummary(judgmentRun([
      judged({ label: "A", verdict: "WARNING", effect: "flagged" }),
      judged({ label: "B", verdict: "NOISSUE" }),
      judged({ label: "C", verdict: "MINOR" }),
    ])),
    "judged 3 nodes: 1 NOISSUE, 1 MINOR, 1 WARNING (1 flagged)"
  );
  assert.equal(
    judgmentRunSummary(judgmentRun(times(2, () => judged({ verdict: "WARNING", effect: "flagged" })))),
    "judged 2 nodes: 2 WARNING (2 flagged)"
  );
});

test("a run's line counts what it verified downstream, more where it verified an item itself", () => {
  const twelve = [
    ...times(10, (i) => judged({ label: `N${i}`, effect: i < 4 ? "verified" : "reviewed" })),
    ...times(2, (i) => judged({ label: `W${i}`, verdict: "WARNING", effect: "flagged" })),
  ];
  assert.equal(
    judgmentRunSummary(judgmentRun(twelve, { run_verified_downstream: 3 })),
    "judged 12 nodes: 10 NOISSUE, 2 WARNING (2 flagged), 3 more verified downstream"
  );
  assert.equal(
    judgmentRunSummary(judgmentRun(
      times(2, (i) => judged({ label: `M${i}`, verdict: "MINOR", effect: "reviewed" })),
      { run_verified_downstream: 1 },
    )),
    "judged 2 nodes: 2 MINOR, 1 verified downstream"
  );
});

test("a Critic's run names what it judged, one kind or the kinds counted", () => {
  const draft = (i: number) => judged({ kind: "prenode", label: `draft:D${i}`, ref: `draft:D${i}` });
  const file = (i: number) => judged({ kind: "file", label: `f${i}.md`, ref: null });
  const completion = (verdict: string) =>
    judged({ kind: "target_completion", label: "T", ref: "t1", verdict });
  assert.equal(judgmentRunSummary(judgmentRun(times(4, draft))), "judged 4 drafts: 4 NOISSUE");
  assert.equal(judgmentRunSummary(judgmentRun(times(2, file))), "judged 2 files: 2 NOISSUE");
  assert.equal(
    judgmentRunSummary(judgmentRun([completion("WARNING"), completion("NOISSUE")])),
    "judged 2 target completions: 1 NOISSUE, 1 WARNING"
  );
  assert.equal(
    judgmentRunSummary(judgmentRun([
      completion("SERIOUS"), file(0), ...times(4, draft),
    ])),
    "judged 6 items: 4 drafts, 1 file, 1 target completion — 5 NOISSUE, 1 SERIOUS"
  );
  assert.equal(
    judgmentRunSummary(judgmentRun(
      [draft(0), judged({ label: "N", verdict: "WARNING", effect: "flagged" }), file(1)],
      { run_verified_downstream: 2 },
    )),
    "judged 3 items: 1 node, 1 draft, 1 file — 2 NOISSUE, 1 WARNING (1 flagged), 2 verified downstream"
  );
});

test("a judgment no dispatch wrote reads as itself, with what it did", () => {
  assert.equal(
    judgmentRunSummary(loneJudgment({ verdict: "WARNING", effect: "flagged" })),
    "judged «X»: WARNING (flagged)"
  );
  assert.equal(
    judgmentRunSummary(loneJudgment({ effect: "verified", cleared_flag: true })),
    "judged «X»: NOISSUE (verified, flag cleared)"
  );
  assert.equal(judgmentRunSummary(loneJudgment({ effect: "reviewed" })), "judged «X»: NOISSUE (reviewed)");
  assert.equal(
    judgmentRunSummary(loneJudgment({ effect: "verified" }, 3)),
    "judged «X»: NOISSUE (verified), 3 more verified downstream"
  );
  assert.equal(judgmentRunSummary(loneJudgment({ verdict: "MINOR" })), "judged «X»: MINOR");
  assert.equal(
    judgmentRunSummary(loneJudgment({ cleared_flag: true }, 1)),
    "judged «X»: NOISSUE (flag cleared), 1 verified downstream"
  );
  assert.equal(
    judgmentRunSummary(loneJudgment({ kind: "prenode", label: "draft:h", ref: "draft:h", verdict: "SERIOUS" })),
    "judged «draft:h»: SERIOUS"
  );
  assert.equal(
    judgmentRunSummary(loneJudgment({ kind: "file", label: "path", ref: null })),
    "judged file «path»: NOISSUE"
  );
  assert.equal(
    judgmentRunSummary(loneJudgment({ kind: "target_completion", label: "T", ref: "t1", verdict: "WARNING" })),
    "judged target completion «T»: WARNING"
  );
});

test("an item of an expanded run reads its verdict and what it did, the label apart", () => {
  const line = (item: Partial<JudgmentRunItem>) => {
    const parts = judgmentItemLine(judged(item));
    return `${parts.before}«${parts.label}»${parts.after}`;
  };
  assert.equal(line({ effect: "verified" }), "«X» — NOISSUE, verified");
  assert.equal(line({ effect: "reviewed" }), "«X» — NOISSUE, reviewed");
  assert.equal(line({ effect: "verified", cleared_flag: true }), "«X» — NOISSUE, verified, flag cleared");
  assert.equal(line({ verdict: "WARNING", effect: "flagged" }), "«X» — WARNING, flagged");
  assert.equal(line({ kind: "prenode", label: "draft:h", verdict: "SERIOUS" }), "«draft:h» — SERIOUS");
  assert.equal(line({ kind: "file", label: "write-up/section-3.md", ref: null }), "«write-up/section-3.md» — NOISSUE");
  assert.equal(
    line({ kind: "target_completion", label: "T", ref: "t1", verdict: "WARNING" }),
    "target completion «T» — WARNING"
  );
  assert.equal(judgmentItemLine(judged({ label: "a <b>" })).label, "a <b>");
});

test("an item's link opens a node or a draft by its label, a target by its id, a file not at all", () => {
  assert.deepEqual(judgmentItemLink(judged({})), { kind: "node", label: "X" });
  assert.deepEqual(
    judgmentItemLink(judged({ kind: "prenode", label: "draft:h", ref: "draft:h" })),
    { kind: "node", label: "draft:h" }
  );
  assert.deepEqual(
    judgmentItemLink(judged({ kind: "target_completion", label: "T", ref: "t1" })),
    { kind: "target", targetId: "t1" }
  );
  assert.deepEqual(judgmentItemLink(judged({ kind: "file", label: "a.md", ref: null })), { kind: "none" });
});

test("a run's line and an item's line say a flag the run raised and left standing, whatever the latest verdict", () => {
  const line = (item: JudgmentRunItem) => {
    const parts = judgmentItemLine(item);
    return `${parts.before}«${parts.label}»${parts.after}`;
  };
  // A pass that verified N and promoted two dependents, then a blocking verdict.
  const blockedAfterPass = judged({ label: "N", ref: "N", verdict: "SERIOUS", effect: "flagged" });
  assert.equal(
    judgmentRunSummary(judgmentRun([blockedAfterPass], { run_verified_downstream: 2 })),
    "judged 1 node: 1 SERIOUS (1 flagged), 2 verified downstream"
  );
  assert.equal(line(blockedAfterPass), "«N» — SERIOUS, flagged");
  // M reviewed, then promoted by U's pass, then blocked.
  const promoted = [
    judged({ label: "M", ref: "M", verdict: "SERIOUS", effect: "flagged" }),
    judged({ label: "U", ref: "U", verdict: "NOISSUE", effect: "verified" }),
  ];
  assert.equal(judgmentRunSummary(judgmentRun(promoted)), "judged 2 nodes: 1 NOISSUE, 1 SERIOUS (1 flagged)");
  assert.deepEqual(promoted.map(line), ["«M» — SERIOUS, flagged", "«U» — NOISSUE, verified"]);
  // A blocking verdict, then a pass that may not clear the flag (P), or an
  // incidental notice below the threshold (Q).
  const standing = [
    judged({ label: "P", ref: "P", verdict: "NOISSUE", effect: "flagged" }),
    judged({ label: "Q", ref: "Q", verdict: "MINOR", effect: "flagged" }),
  ];
  assert.equal(judgmentRunSummary(judgmentRun(standing)), "judged 2 nodes: 1 NOISSUE, 1 MINOR (2 flagged)");
  assert.deepEqual(standing.map(line), ["«P» — NOISSUE, flagged", "«Q» — MINOR, flagged"]);
  assert.equal(
    judgmentRunSummary(loneJudgment({ verdict: "NOISSUE", effect: "flagged" })),
    "judged «X»: NOISSUE (flagged)"
  );
  // A review pass, then a verdict that records.
  const reviewed = judged({ label: "R", ref: "R", verdict: "MINOR", effect: "reviewed" });
  assert.equal(judgmentRunSummary(judgmentRun([reviewed])), "judged 1 node: 1 MINOR");
  assert.equal(line(reviewed), "«R» — MINOR, reviewed");
  assert.equal(judgmentRunSummary(loneJudgment({ verdict: "MINOR", effect: "reviewed" })), "judged «X»: MINOR (reviewed)");
});

test("changeSummary reads a judgment with its verdict, and a review pass, a curation, a revision, a setting's change and an edit proposal as a sentence", () => {
  const row = (operation: string, partial: Partial<ChangeRow> = {}) =>
    changeSummary(change({ operation, node_label_snapshot: "X", target_label_snapshot: "X", ...partial }));
  const config = (operation: string) =>
    changeSummary(change({ operation, target_kind: "config", target_id: "path", target_label_snapshot: "path", field: "leaf", new_value: "v" }));
  assert.equal(row("judge_node", { new_value: "WARNING" }), "judged «X»: WARNING");
  assert.equal(
    changeSummary(change({ operation: "judge_file", node_label_snapshot: "path", target_label_snapshot: "path", new_value: "NOISSUE" })),
    "judged file «path»: NOISSUE"
  );
  assert.equal(
    changeSummary(change({ operation: "judge_target_completion", target_kind: "target", target_id: "t1", target_label_snapshot: "T", new_value: "WARNING" })),
    "judged target completion «T»: WARNING"
  );
  assert.equal(row("review_pass"), "review passed on «X»");
  assert.equal(row("curate_review_off", { field: "draft_handle", new_value: "draft:h" }), "curated «X» with review off");
  assert.equal(
    row("curate_review_override", { field: "draft_handle", new_value: "draft:h" }),
    "curated «X» on the user's own judgement"
  );
  assert.equal(row("readvance_revision", { field: "revision", old_value: "1", new_value: "2" }), "«X» moved to revision 2");
  assert.equal(row("readvance_revision", { field: "revision" }), "«X» moved to a new revision");
  assert.equal(config("update_user_scope"), "updated «path» for all of the user's projects");
  assert.equal(config("stage_config_edit"), "proposed a change to «path»");
  assert.equal(config("accept_config_edit"), "accepted the proposed change to «path»");
  assert.equal(config("reject_config_edit"), "rejected the proposed change to «path»");
  assert.equal(row("propose_edit", { new_value: "rationale" }), "proposed an edit to «X»");
  assert.equal(row("accept_edit_proposal", { new_value: "rationale" }), "accepted the proposed edit to «X»");
  assert.equal(row("reject_edit_proposal", { old_value: "rationale" }), "rejected the proposed edit to «X»");
  // the promotion keeps its own line
  assert.equal(row("verify"), "verified «X»");
  // an operation the function does not know still reads its raw name
  assert.equal(row("paper_fetch_pdf"), "paper_fetch_pdf «X»");
});

test("every judgment and a judgment entry file under Judgments, whatever they judged", () => {
  const rows: Array<Pick<ChangeRow, "operation" | "target_kind">> = [
    { operation: "judge_node", target_kind: "node" },
    { operation: "judge_prenode", target_kind: "node" },
    { operation: "judge_file", target_kind: "node" },
    { operation: "judge_target_completion", target_kind: "target" },
    { operation: "judgment_run", target_kind: "node" },
  ];
  for (const row of rows) {
    assert.equal(changeCategory(row), "judgments", row.operation);
    assert.equal(pulseDisplayOp({ ...row, field: "verdict" }), "judge", row.operation);
    assert.equal(pulseRowKey({ ...row, field: null }), "judgments:judge", row.operation);
  }
  // the promotion and the review pass stay where they were
  assert.equal(pulseRowKey(change({ operation: "review_pass" })), "nodes:verify");
});

test("the categories hold Judgments after Flags, and its one type in the taxonomy", () => {
  const ids = PULSE_CATEGORIES.map((category) => category.id);
  assert.equal(ids.indexOf("judgments"), ids.indexOf("flags") + 1);
  const category = PULSE_CATEGORIES.find((c) => c.id === "judgments")!;
  assert.deepEqual([category.label, category.icon], ["Judgments", "⚖"]);
  const group = PULSE_TAXONOMY.find((g) => g.category === "judgments")!;
  assert.deepEqual(group.ops, [{ op: "judge", label: "judged" }]);
});

// ---- every operation the change log records ----

/** The operations the change log records for nodes, settings and the products
 *  a Critic judges, each once with the `field` its row carries. */
const TABLE_OPERATIONS: Array<{ operation: string; field: string | null }> = JSON.parse(
  fs.readFileSync(path.join(process.cwd(), "src", "test", "fixtures", "change-operations.json"), "utf8")
);

test("every operation the change log records reads as a sentence, never its raw name", () => {
  assert.ok(TABLE_OPERATIONS.length > 0);
  for (const { operation, field } of TABLE_OPERATIONS) {
    const text = changeSummary(change({
      operation,
      field,
      node_label_snapshot: "Energy",
      target_label_snapshot: "Energy",
      old_value: "before",
      new_value: "after",
    }));
    if (operation.includes("_")) {
      assert.ok(!text.includes(operation), `${operation} prints its raw name: ${text}`);
    } else {
      assert.notEqual(text, `${operation} «Energy»`, `${operation} prints its raw name`);
    }
  }
});

// ---- the incomplete-report mark -------------------------------------------------

test("a target card marks an incomplete report where the row says so, and only there", () => {
  assert.equal(targetMarksIncompleteReport({ state: "inflight", incomplete_report: true }), true);
  assert.equal(targetMarksIncompleteReport({ state: "inflight", incomplete_report: false }), false);
  // The state alone marks nothing: an in-flight target may have a round running.
  assert.equal(targetMarksIncompleteReport({ state: "inflight" }), false);
  for (const state of ["draft", "ready", "queued", "blocked", "completed"] as const) {
    assert.equal(targetMarksIncompleteReport({ state }), false, state);
  }
});

test("a row of any other state is unmarked, though it carries incomplete_report", () => {
  for (const state of ["draft", "ready", "queued", "blocked", "completed"] as const) {
    assert.equal(targetMarksIncompleteReport({ state, incomplete_report: true }), false, state);
  }
});
