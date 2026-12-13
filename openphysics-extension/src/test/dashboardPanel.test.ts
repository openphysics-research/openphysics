// Importing the vscode double first installs the `require("vscode")` hook before
// dashboardPanel (which imports vscode) loads below.
import {
  recorded,
  resetVscodeMock,
  responses,
  vscodeMock,
} from "./vscodeMock";
import { DashboardPanel } from "../panels/dashboardPanel";
import { RELEASE_NOTES_SEEN_KEY } from "../releaseNotes";
import { makeMemento, tmpDir } from "./backendFixture";

import { strict as assert } from "node:assert";
import { afterEach, test } from "node:test";
import { JSDOM } from "jsdom";
import type * as vscode from "vscode";
import type { WorkflowPanelDeps } from "../panels/_workflowShared";
import type { BackendVersionState } from "../dashboardModel";
import { TypedEventRegistry } from "../api/typedEvents";
import type {
  AttentionItem,
  ChangeRow,
  JudgmentRunItem,
  NodeEditProposal,
  TargetEnvelope,
  TargetRow,
} from "../types";
import { installSmartFieldRuntime } from "./smartFieldRuntime";
import { installKatexStub, mathNodes, mathSources } from "./katexStub";
import {
  TARGET_INCOMPLETE_REPORT_HOVER,
  TARGET_INCOMPLETE_REPORT_LABEL,
  TARGET_STATE_HOVERS,
} from "../vocabLabels";

const registry = { subscribe: () => () => undefined } as unknown as TypedEventRegistry;

/** What the extension shell around the panel looks like: which assistant the
 *  project runs on. It decides affordances the inbox offers. */
interface Harness {
  lastError?: string;
  provider?: string;
  /** The daemon's served `capabilities.skill_command_prefix`, when it serves one. */
  skillCommandPrefix?: string;
  clientProvider?: WorkflowPanelDeps["clientProvider"];
  appendLine?: WorkflowPanelDeps["appendLine"];
}

function makeDeps(
  updateAvailable: boolean,
  client?: Record<string, unknown>,
  versions?: BackendVersionState,
  harness?: Harness
): WorkflowPanelDeps {
  return {
    context: {
      extensionUri: vscodeMock.Uri.file(tmpDir()),
      workspaceState: { get: () => undefined, update: async () => undefined },
      globalState: { get: () => undefined, update: async () => undefined },
    } as unknown as vscode.ExtensionContext,
    // Undefined client → open()'s reloadAll short-circuits (no fetches) and still
    // posts the status, so postStatus runs with just the backend-update dep.
    clientProvider: harness?.clientProvider ?? (async () => client as never),
    snapshotProvider: () =>
      ({
        connected: false,
        lastError: harness?.lastError,
        readiness: [],
        capabilities: [],
        skillManifests: [],
        ...(harness?.provider
          ? {
              provider: {
                provider: harness.provider,
                ...(harness.skillCommandPrefix !== undefined
                  ? { capabilities: { skill_command_prefix: harness.skillCommandPrefix } }
                  : {}),
              },
            }
          : {}),
      } as never),
    refresh: async () => undefined,
    appendLine: harness?.appendLine ?? (() => undefined),
    getBackendUpdateAvailable: () => updateAvailable,
    getBackendVersionState: () => versions,
  };
}

async function openReadyStatus(
  updateAvailable: boolean,
  harness?: Harness
): Promise<Record<string, unknown>> {
  resetVscodeMock();
  const panel = new DashboardPanel(makeDeps(updateAvailable, undefined, undefined, harness), registry);
  await panel.open();
  // Flush the queued posts by completing the webview's ready handshake.
  recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  const status = [...recorded.posted]
    .reverse()
    .find((m): m is Record<string, unknown> => (m as { type?: string })?.type === "status");
  assert.ok(status, "the dashboard posted a status message");
  return status;
}

test("dashboard status advertises the Upgrade affordance when a backend update is available", async () => {
  const status = await openReadyStatus(true);
  assert.equal(status.backendUpdateAvailable, true);
});

test("dashboard status withholds the Upgrade affordance when the backend is current", async () => {
  const status = await openReadyStatus(false);
  assert.equal(status.backendUpdateAvailable, false);
});

test("dashboard status carries the prefix the daemon serves for the active provider", async () => {
  // An OpenCode 1 install: the served prefix wins over the table's `@`.
  const served = await openReadyStatus(false, { provider: "opencode", skillCommandPrefix: "/" });
  assert.equal(served.skillPrefix, "/");
  // An older daemon serves none, and the table answers.
  const unserved = await openReadyStatus(false, { provider: "opencode" });
  assert.equal(unserved.skillPrefix, "@");
  // No active provider: no prefix.
  const none = await openReadyStatus(false);
  assert.equal(none.skillPrefix, "");
});

// ---- target-write envelope handling -----------------------------------------

function targetRow(over: Partial<TargetRow> = {}): TargetRow {
  return {
    id: "t1",
    label: "Blocked target",
    type: "essential",
    deliverables: ["d"],
    steps: [],
    suggested_nodes: [],
    suggested_artifacts: [],
    one_off_instructions: [],
    make_plan_if_none_present: false,
    state: "blocked",
    active: true,
    dependencies: [],
    pending_edit: null,
    created_at: "2026-01-01T00:00:00Z",
    last_modified_at: "2026-01-01T00:00:00Z",
    ...over,
  } as TargetRow;
}

/** Open a dashboard against a stub client and complete the ready handshake so
 *  posts land in `recorded.posted` synchronously. */
async function openWith(
  client: Record<string, unknown>,
  versions?: BackendVersionState,
  harness?: Harness,
  events?: TypedEventRegistry
): Promise<DashboardPanel> {
  resetVscodeMock();
  const panel = new DashboardPanel(makeDeps(false, client, versions, harness), events ?? registry);
  await panel.open();
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  return panel;
}

function send(message: unknown): Promise<void> {
  return recorded.webviewPanels.at(-1)!.__receive(message);
}

function postsOfType(type: string): Array<Record<string, unknown>> {
  return recorded.posted.filter(
    (m): m is Record<string, unknown> => (m as { type?: string })?.type === type
  );
}

/** The card the board last carried for `id`, as the webview receives it. A
 *  per-target error is state on this model, so this is where a refusal shows. */
function lastCard(id: string): Record<string, unknown> | undefined {
  const posts = postsOfType("targets");
  assert.ok(posts.length, "the dashboard posted a targets message");
  const cards = posts.at(-1)!.cards as Array<Record<string, unknown>>;
  return cards.find((c) => c.id === id);
}

/** The error the board last carried for `id` (null when the card is clean). */
function lastCardError(id: string): unknown {
  const card = lastCard(id);
  assert.ok(card, `the board carried a card for ${id}`);
  return card.error;
}

const emptyReads = {
  listTargets: async () => [] as TargetRow[],
  listNodeSummaries: async () => [],
  listFlaggedNodes: async () => [] as string[],
  attention: async () => ({ items: [], counts_by_tier: {}, total: 0, top_tier: null, generated_at: "" }),
  changes: async () => ({ changes: [] }),
};

/** The reads with `t1` on the board, so the card that carries a refusal exists.
 *  A per-target error rides the card model, so a test asserting one has to
 *  serve the card it rides on. */
function readsServingTarget(over: Partial<TargetRow> = {}) {
  return {
    ...emptyReads,
    listTargets: async () => [targetRow(over)],
  };
}

/** The reads with a fixed attention list, so the inbox models can be asserted. */
function readsServing(items: AttentionItem[]) {
  return {
    ...emptyReads,
    attention: async () => ({
      items,
      counts_by_tier: {},
      total: items.length,
      top_tier: items.length ? items[0].tier : null,
      generated_at: "",
    }),
  };
}

/** The last posted inbox list, as the webview receives it. */
function lastInboxItems(): Array<Record<string, unknown>> {
  const posts = postsOfType("inbox");
  assert.ok(posts.length, "the dashboard posted an inbox message");
  return posts.at(-1)!.items as Array<Record<string, unknown>>;
}

test("target-active surfaces the {ok:false} envelope instead of silently snapping back", async () => {
  const client = {
    ...readsServingTarget(),
    setTargetActive: async (): Promise<TargetEnvelope> => ({
      ok: false,
      errors: [{ message: "target is queued; unset active from the queue instead" }],
    }),
  };
  await openWith(client);
  await send({ type: "target-active", targetId: "t1", active: false });

  assert.match(String(lastCardError("t1")), /queued/, "the rejection reached the card");
});

test("target-delete surfaces the {ok:false} envelope after a confirmed delete", async () => {
  let deleted = false;
  const client = {
    ...readsServingTarget(),
    previewTargetDelete: async () => ({ ok: true as const, removes: { husks: [], stages: [] } }),
    deleteTarget: async () => {
      deleted = true;
      return { ok: false as const, errors: [{ message: "Target not found: t1" }] };
    },
  };
  await openWith(client);
  responses.showWarningMessage.push("Delete");
  await send({ type: "target-delete", targetId: "t1", label: "Blocked target" });

  assert.ok(deleted, "the confirmed delete reached the client");
  assert.match(String(lastCardError("t1")), /not found/i);
});

test("target-delete confirms against the dry run, which names what goes with the target", async () => {
  const calls: string[] = [];
  const client = {
    ...readsServingTarget(),
    previewTargetDelete: async (id: string) => {
      calls.push(`preview:${id}`);
      return {
        ok: true as const,
        deleted: false,
        dry_run: true,
        removes: {
          husks: [{ label: "draft:AREA_LAW", uid: "node-1" }],
          stages: [
            {
              draft_handle: "draft:AREA_LAW",
              uid: "stage-1",
              resolution_state: "abandoned",
              products: [],
            },
          ],
        },
      };
    },
    deleteTarget: async (id: string) => {
      calls.push(`delete:${id}`);
      return { ok: true as const, id, deleted: true };
    },
  };
  await openWith(client);
  responses.showWarningMessage.push("Delete");
  await send({ type: "target-delete", targetId: "t1", label: "Blocked target" });

  assert.deepEqual(calls, ["preview:t1", "delete:t1"], "the dry run runs before the delete");
  const prompt = String(recorded.showWarningMessage.at(-1)![0]);
  assert.match(prompt, /1 abandoned Stage \(“draft:AREA_LAW”\) and 1 prenode husk\./);
});

test("target-delete surfaces a refusing dry run without asking the user to confirm", async () => {
  let deleted = 0;
  const client = {
    ...readsServingTarget(),
    previewTargetDelete: async () => ({
      ok: false as const,
      errors: [{ message: "Target 'Blocked target' still has an open prenode (draft:AREA_LAW)" }],
    }),
    deleteTarget: async () => {
      deleted += 1;
      return { ok: true as const, deleted: true };
    },
  };
  await openWith(client);
  responses.showWarningMessage.push("Delete");
  await send({ type: "target-delete", targetId: "t1", label: "Blocked target" });

  assert.equal(recorded.showWarningMessage.length, 0, "no confirmation for a delete that would refuse");
  assert.equal(deleted, 0, "nothing was deleted");
  assert.match(String(lastCardError("t1")), /open prenode/);
});

test("target-delete aborts when the confirmation is dismissed", async () => {
  let deleted = 0;
  const client = {
    ...readsServingTarget(),
    previewTargetDelete: async () => ({ ok: true as const, removes: { husks: [], stages: [] } }),
    deleteTarget: async () => {
      deleted += 1;
      return { ok: true as const, deleted: true };
    },
  };
  await openWith(client);
  // No queued answer: the modal comes back undefined, the way a dismissal does.
  await send({ type: "target-delete", targetId: "t1", label: "Blocked target" });

  assert.equal(recorded.showWarningMessage.length, 1, "the user was asked");
  assert.equal(deleted, 0, "a dismissed confirmation never deletes");
});

test("accept-blocked requires the confirm dialog before it calls the daemon", async () => {
  let called = 0;
  const client = {
    ...emptyReads,
    acceptBlockedTarget: async () => {
      called += 1;
      return { ok: true as const, target: targetRow({ state: "completed" }) };
    },
  };
  await openWith(client);
  // Dismissing the modal (undefined) must abort before the reason box.
  await send({ type: "target-accept-blocked", targetId: "t1", label: "Blocked target" });

  assert.equal(called, 0, "a dismissed confirm never commits the acceptance");
  assert.equal(recorded.showInputBox.length, 0, "no reason is collected once the confirm is declined");
});

test("accept-blocked posts {reason} only after a confirm and a non-empty reason", async () => {
  const calls: Array<[string, string]> = [];
  const client = {
    ...readsServingTarget(),
    acceptBlockedTarget: async (id: string, reason: string) => {
      calls.push([id, reason]);
      return { ok: true as const, target: targetRow({ state: "completed" }) };
    },
  };
  await openWith(client);
  responses.showWarningMessage.push("Accept blocked");
  responses.showInputBox.push("  numerics blocker is a nice-to-have  ");
  await send({ type: "target-accept-blocked", targetId: "t1", label: "Blocked target" });

  assert.deepEqual(calls, [["t1", "numerics blocker is a nice-to-have"]]);
  assert.equal(lastCardError("t1"), null, "a successful acceptance leaves the card clean");
});

test("accept-blocked aborts when the reason box is dismissed", async () => {
  let called = 0;
  const client = {
    ...emptyReads,
    acceptBlockedTarget: async () => {
      called += 1;
      return { ok: true as const, target: targetRow() };
    },
  };
  await openWith(client);
  responses.showWarningMessage.push("Accept blocked");
  // undefined = the user pressed Escape on the reason prompt.
  await send({ type: "target-accept-blocked", targetId: "t1", label: "Blocked target" });

  assert.equal(called, 0, "an accepted blocker always carries a recorded reason");
});

test("accept-blocked surfaces a domain rejection at the card", async () => {
  const client = {
    ...readsServingTarget(),
    acceptBlockedTarget: async () => ({
      ok: false as const,
      errors: [{ message: "target 't1' has no closing report to accept." }],
    }),
  };
  await openWith(client);
  responses.showWarningMessage.push("Accept blocked");
  responses.showInputBox.push("good enough");
  await send({ type: "target-accept-blocked", targetId: "t1", label: "Blocked target" });

  assert.match(String(lastCardError("t1")), /no closing report/);
});

// ---- resume: the blocked exit that keeps the revision -----------------------

test("resume requires the confirm dialog before it calls the daemon", async () => {
  let called = 0;
  const client = {
    ...emptyReads,
    resumeTarget: async () => {
      called += 1;
      return { ok: true as const, target: targetRow({ state: "ready" }) };
    },
  };
  await openWith(client);
  // Dismissing the modal (undefined) must abort before the reason box.
  await send({ type: "target-resume", targetId: "t1", label: "Blocked target" });

  assert.equal(called, 0, "a dismissed confirm never resumes the target");
  assert.equal(recorded.showInputBox.length, 0, "no reason is collected once the confirm is declined");
});

test("the resume confirm names what separates it from a revising edit", async () => {
  await openWith({ ...emptyReads, resumeTarget: async () => ({ ok: true as const }) });
  await send({ type: "target-resume", targetId: "t1", label: "Blocked target" });

  const prompt = String(recorded.showWarningMessage.at(-1)![0]);
  assert.match(prompt, /same revision/);
  assert.match(prompt, /plan is unchanged/);
  assert.match(prompt, /Edit the target instead when the plan itself has to change/);
});

test("resume posts {reason} only after a confirm and a non-empty reason", async () => {
  const calls: Array<[string, string]> = [];
  const client = {
    ...readsServingTarget(),
    resumeTarget: async (id: string, reason: string) => {
      calls.push([id, reason]);
      return { ok: true as const, target: targetRow({ state: "ready" }) };
    },
  };
  await openWith(client);
  responses.showWarningMessage.push("Resume");
  responses.showInputBox.push("  answered the critic's scoping question  ");
  await send({ type: "target-resume", targetId: "t1", label: "Blocked target" });

  assert.deepEqual(calls, [["t1", "answered the critic's scoping question"]]);
  assert.equal(lastCardError("t1"), null, "a successful resume leaves the card clean");
});

test("resume aborts when the reason box is dismissed", async () => {
  let called = 0;
  const client = {
    ...emptyReads,
    resumeTarget: async () => {
      called += 1;
      return { ok: true as const, target: targetRow() };
    },
  };
  await openWith(client);
  responses.showWarningMessage.push("Resume");
  // undefined = the user pressed Escape on the reason prompt.
  await send({ type: "target-resume", targetId: "t1", label: "Blocked target" });

  assert.equal(called, 0, "a resumption always carries a recorded reason");
});

test("resume surfaces a domain rejection at the card", async () => {
  const client = {
    ...readsServingTarget(),
    resumeTarget: async () => ({
      ok: false as const,
      errors: [{ message: "target 't1' is not blocked." }],
    }),
  };
  await openWith(client);
  responses.showWarningMessage.push("Resume");
  responses.showInputBox.push("settled");
  await send({ type: "target-resume", targetId: "t1", label: "Blocked target" });

  assert.match(String(lastCardError("t1")), /is not blocked/);
});

test("mark-completed requires the confirm dialog before it calls the daemon", async () => {
  let called = 0;
  const client = {
    ...emptyReads,
    completeTarget: async () => {
      called += 1;
      return { ok: true as const, target: targetRow({ state: "completed" }) };
    },
  };
  await openWith(client);
  // Dismissing the modal (undefined) must abort: the confirm *is* the gate this
  // action replaces.
  await send({ type: "target-complete", targetId: "t1", label: "Blocked target" });

  assert.equal(called, 0, "a dismissed confirm never completes the target");
});

test("mark-completed calls the daemon after the confirm and clears the card error", async () => {
  const calls: string[] = [];
  const client = {
    ...readsServingTarget(),
    completeTarget: async (id: string) => {
      calls.push(id);
      return { ok: true as const, target: targetRow({ state: "completed" }) };
    },
  };
  await openWith(client);
  responses.showWarningMessage.push("Mark completed");
  await send({ type: "target-complete", targetId: "t1", label: "Blocked target" });

  assert.deepEqual(calls, ["t1"]);
  assert.equal(lastCardError("t1"), null, "a successful completion leaves the card clean");
});

test("mark-completed surfaces a domain rejection at the card", async () => {
  const client = {
    ...readsServingTarget(),
    completeTarget: async () => ({
      ok: false as const,
      errors: [{ message: "target 't1' is already completed." }],
    }),
  };
  await openWith(client);
  responses.showWarningMessage.push("Mark completed");
  await send({ type: "target-complete", targetId: "t1", label: "Blocked target" });

  assert.match(String(lastCardError("t1")), /already completed/);
});

test("a revision-bumping update surfaces the daemon's revision_warning", async () => {
  const warning =
    "Content edit bumped target 't1' to revision 2. Prior-revision artifacts are superseded.";
  const client = {
    ...emptyReads,
    postTargetUpdate: async (): Promise<TargetEnvelope> => ({
      ok: true,
      target: targetRow({ revision_warning: warning }),
    }),
  };
  await openWith(client);
  await send({ type: "target-update", targetId: "t1", payload: { type: "stretch" } });

  const warnings = postsOfType("target-revision-warning");
  assert.equal(warnings.length, 1, "the bump reached the card");
  assert.equal(warnings[0].targetId, "t1");
  assert.equal(warnings[0].message, warning);
  assert.equal(recorded.showWarningMessage.length, 1, "and the user got a toast");
});

test("an ordinary update posts no revision warning", async () => {
  const client = {
    ...emptyReads,
    postTargetUpdate: async (): Promise<TargetEnvelope> => ({ ok: true, target: targetRow() }),
  };
  await openWith(client);
  await send({ type: "target-update", targetId: "t1", payload: { type: "stretch" } });

  assert.equal(postsOfType("target-revision-warning").length, 0);
});

test("accepting a pending edit surfaces the revision_warning it carries", async () => {
  const warning = "Content edit bumped target 't1' to revision 3.";
  const calls: unknown[][] = [];
  const client = {
    ...emptyReads,
    resolveTargetPendingEdit: async (...args: unknown[]): Promise<TargetEnvelope> => {
      calls.push(args);
      return { ok: true, target: targetRow({ revision_warning: warning }) };
    },
  };
  await openWith(client);
  await send({ type: "target-pending-edit", targetId: "t1", accept: true, editToken: "tok-shown" });

  assert.deepEqual(calls, [["t1", true, "tok-shown"]], "the token the page sent is passed on as it came");

  const warnings = postsOfType("target-revision-warning");
  assert.equal(warnings.length, 1);
  assert.equal(warnings[0].message, warning);
});

test("a transition surfaces a revision_warning when the daemon attaches one", async () => {
  const warning = "Content edit bumped target 't1' to revision 4.";
  const client = {
    ...emptyReads,
    transitionTarget: async (): Promise<TargetEnvelope> => ({
      ok: true,
      target: targetRow({ state: "ready", revision_warning: warning }),
    }),
  };
  await openWith(client);
  await send({ type: "target-transition", targetId: "t1", toState: "ready" });

  const warnings = postsOfType("target-revision-warning");
  assert.equal(warnings.length, 1);
  assert.equal(warnings[0].message, warning);
});

// ---- editing a target whose dispatch is still live -------------------------
//
// The store refuses a substantive edit while a dispatch is in motion, for every
// actor: a subagent may be working the current revision. Stopping it is the
// failed-dispatch declaration, which stops the loop deliberately. The panel
// therefore confirms the trade with the user, then performs it in order —
// declare failed, then edit — and the edit is what bumps, once, when the
// revision has produced work.

function inflightReads(over: Partial<TargetRow> = {}) {
  return {
    ...emptyReads,
    listTargets: async () => [targetRow({ state: "inflight", ...over })],
  };
}

test("a content edit on a live dispatch stops the loop first, then edits", async () => {
  const calls: string[] = [];
  const client = {
    ...inflightReads(),
    transitionTarget: async (_id: string, toState: string): Promise<TargetEnvelope> => {
      calls.push(`transition:${toState}`);
      return { ok: true, target: targetRow({ state: "ready" }) };
    },
    postTargetUpdate: async (): Promise<TargetEnvelope> => {
      calls.push("update");
      return { ok: true, target: targetRow({ state: "ready", revision_warning: "bumped to 2" }) };
    },
  };
  await openWith(client);
  responses.showWarningMessage.push("Supersede loop & edit");
  await send({ type: "target-update", targetId: "t1", payload: { deliverables: ["new"] } });

  // Order matters: the revert is what makes the edit applicable at all.
  assert.deepEqual(calls, ["transition:ready", "update"]);
  // The edit is the bump, so its warning is the one the user hears about.
  const warnings = postsOfType("target-revision-warning");
  assert.equal(warnings.length, 1);
  assert.equal(warnings[0].message, "bumped to 2");
});

test("cancelling the supersede dialog writes nothing", async () => {
  const calls: string[] = [];
  const client = {
    ...inflightReads(),
    transitionTarget: async (): Promise<TargetEnvelope> => {
      calls.push("transition");
      return { ok: true, target: targetRow() };
    },
    postTargetUpdate: async (): Promise<TargetEnvelope> => {
      calls.push("update");
      return { ok: true, target: targetRow() };
    },
  };
  await openWith(client);
  responses.showWarningMessage.push(undefined);
  await send({ type: "target-update", targetId: "t1", payload: { deliverables: ["new"] } });

  assert.deepEqual(calls, [], "neither the revert nor the edit ran");
});

test("a non-superseding edit on a live dispatch needs no confirmation", async () => {
  const calls: string[] = [];
  const client = {
    ...inflightReads(),
    transitionTarget: async (): Promise<TargetEnvelope> => {
      calls.push("transition");
      return { ok: true, target: targetRow() };
    },
    postTargetUpdate: async (): Promise<TargetEnvelope> => {
      calls.push("update");
      return { ok: true, target: targetRow() };
    },
  };
  await openWith(client);
  // `suggested_nodes` is a hint, not produced work — the store applies it in
  // place with no bump, so there is nothing to supersede and nothing to ask.
  await send({ type: "target-update", targetId: "t1", payload: { suggested_nodes: ["H"] } });

  assert.deepEqual(calls, ["update"]);
  assert.equal(recorded.showWarningMessage.length, 0, "no dialog");
});

test("a failed revert abandons the edit and reports it", async () => {
  const calls: string[] = [];
  const client = {
    ...inflightReads(),
    transitionTarget: async (): Promise<TargetEnvelope> => {
      calls.push("transition");
      return { ok: false, errors: [{ message: "target is already completed" }] };
    },
    postTargetUpdate: async (): Promise<TargetEnvelope> => {
      calls.push("update");
      return { ok: true, target: targetRow() };
    },
  };
  await openWith(client);
  responses.showWarningMessage.push("Supersede loop & edit");
  await send({ type: "target-update", targetId: "t1", payload: { deliverables: ["new"] } });

  // Without stopping the loop the edit cannot land, so it must not be attempted.
  assert.deepEqual(calls, ["transition"]);
  assert.match(String(lastCardError("t1")), /already completed/);
});

// ---- per-target errors as render-pulled state --------------------------------
//
// A refusal is state the board carries on the card, not a message racing the
// repaint that would have wiped it. So the assertions below are all of the form
// "the card the host posted carries (or no longer carries) the error" — and
// every re-render reproduces it, because it is read where the card is built.

test("a draft refused on Mark ready carries the summary without reaching the daemon", async () => {
  const calls: string[] = [];
  const client = {
    // A draft with no deliverables is exactly what the pre-check refuses.
    ...readsServingTarget({ state: "draft", deliverables: [] }),
    transitionTarget: async (): Promise<TargetEnvelope> => {
      calls.push("transition");
      return { ok: true, target: targetRow({ state: "ready" }) };
    },
  };
  await openWith(client);
  await send({ type: "target-transition", targetId: "t1", toState: "ready" });

  assert.deepEqual(calls, [], "the pre-check refuses before the daemon is asked");
  const error = String(lastCardError("t1"));
  assert.ok(error && error !== "null", `the summary reached the card; got ${error}`);
  // The offending field is named on its own status line as well as by the button.
  const fieldErrors = postsOfType("smartfield:error");
  assert.ok(
    fieldErrors.some((m) => String(m.fieldId).startsWith("target:t1:")),
    "the offending field is marked too"
  );
});

test("a transition the daemon refuses at the backstop carries its reason", async () => {
  const client = {
    ...readsServingTarget({ state: "draft" }),
    transitionTarget: async (): Promise<TargetEnvelope> => ({
      ok: false,
      errors: [{ message: "target 't1' has no deliverables" }],
    }),
  };
  await openWith(client);
  await send({ type: "target-transition", targetId: "t1", toState: "ready" });

  assert.match(String(lastCardError("t1")), /no deliverables/);
});

test("a refused pending-edit resolve carries its reason at the card, and the board is read again", async () => {
  let reads = 0;
  const calls: unknown[][] = [];
  const client = {
    ...readsServingTarget(),
    listTargets: async () => {
      reads += 1;
      return [targetRow()];
    },
    resolveTargetPendingEdit: async (...args: unknown[]): Promise<TargetEnvelope> => {
      calls.push(args);
      return { ok: false, errors: [{ message: "The staged edit changed since it was shown." }] };
    },
  };
  await openWith(client);
  const before = reads;
  await send({ type: "target-pending-edit", targetId: "t1", accept: true, editToken: "tok-shown" });

  assert.deepEqual(calls, [["t1", true, "tok-shown"]]);
  assert.match(String(lastCardError("t1")), /changed since it was shown/);
  assert.equal(reads, before + 1, "the refusal is followed by a read of the board");
});

test("a pending-edit message with no token passes none on", async () => {
  const calls: unknown[][] = [];
  const client = {
    ...readsServingTarget(),
    resolveTargetPendingEdit: async (...args: unknown[]): Promise<TargetEnvelope> => {
      calls.push(args);
      return { ok: true, target: targetRow() };
    },
  };
  await openWith(client);
  await send({ type: "target-pending-edit", targetId: "t1", accept: false, editToken: null });

  assert.deepEqual(calls, [["t1", false, null]]);
});

test("a later successful write clears the error the refused one left", async () => {
  let refuse = true;
  const client = {
    ...readsServingTarget(),
    postTargetUpdate: async (): Promise<TargetEnvelope> => {
      if (refuse) {
        return { ok: false, errors: [{ message: "unknown dependency label" }] };
      }
      return { ok: true, target: targetRow() };
    },
  };
  await openWith(client);
  await send({ type: "target-update", targetId: "t1", payload: { type: "stretch" } });
  assert.match(String(lastCardError("t1")), /unknown dependency/);

  refuse = false;
  await send({ type: "target-update", targetId: "t1", payload: { type: "essential" } });
  assert.equal(lastCardError("t1"), null, "the write that succeeded cleared it");
});

test("a successful Active toggle clears the error a refused one left", async () => {
  let refuse = true;
  const client = {
    ...readsServingTarget(),
    setTargetActive: async (): Promise<TargetEnvelope> => {
      if (refuse) {
        return {
          ok: false,
          errors: [{ message: "target is queued; unset active from the queue instead" }],
        };
      }
      return { ok: true, target: targetRow({ active: true }) };
    },
  };
  await openWith(client);
  await send({ type: "target-active", targetId: "t1", active: false });
  assert.match(String(lastCardError("t1")), /queued/, "the refusal reached the card");

  // Every other write site clears on success; this one has to as well, or the
  // refusal is reproduced from state forever — the toggle would work while the
  // card kept insisting it had not.
  refuse = false;
  await send({ type: "target-active", targetId: "t1", active: true });
  assert.equal(lastCardError("t1"), null, "the toggle that landed cleared it");
});

test("an error for a target deleted elsewhere is not kept", async () => {
  let targets = [targetRow()];
  const client = {
    ...emptyReads,
    listTargets: async () => targets,
    setTargetActive: async (): Promise<TargetEnvelope> => ({
      ok: false,
      errors: [{ message: "target is queued; unset active from the queue instead" }],
    }),
  };
  await openWith(client);
  await send({ type: "target-active", targetId: "t1", active: false });
  assert.match(String(lastCardError("t1")), /queued/);

  // Another session deletes the target. This panel's own delete handler — which
  // clears the entry itself — never runs; the board simply comes back without
  // the card, which is the only way the panel hears about it. So the pruning
  // where the card models are built is what has to drop the error.
  targets = [];
  await send({ type: "refresh" });
  assert.deepEqual(
    (postsOfType("targets").at(-1)!.cards as unknown[]),
    [],
    "the target is gone from the board"
  );

  // Its error went with it, so a target later arriving under that id starts
  // clean rather than inheriting a message about a card that no longer exists.
  targets = [targetRow()];
  await send({ type: "refresh" });
  assert.equal(lastCardError("t1"), null, "a target arriving under that id starts clean");
});

test("an unrelated refresh reproduces a standing error rather than dropping it", async () => {
  const client = {
    ...readsServingTarget(),
    setTargetActive: async (): Promise<TargetEnvelope> => ({
      ok: false,
      errors: [{ message: "target is queued; unset active from the queue instead" }],
    }),
  };
  const panel = await openWith(client);
  await send({ type: "target-active", targetId: "t1", active: false });
  assert.match(String(lastCardError("t1")), /queued/);

  // A refresh that has nothing to do with the refusal (an SSE repaint, say)
  // rebuilds the card — and rebuilds it from the same state, so the error is
  // still there. Under the old push model this repaint is what wiped it.
  await panel.refresh();
  assert.match(
    String(lastCardError("t1")),
    /queued/,
    "the error is reproduced from state, not lost to the repaint"
  );
});

// ---- inbox: staged config edits -----------------------------------------------

function attentionItem(over: Partial<AttentionItem>): AttentionItem {
  return {
    id: "config_pending_edit:1",
    tier: 2,
    type: "config_pending_edit",
    title: "Proposed setting change: workflow.max_rounds → 6",
    deep_link: { kind: "settings", path: "workflow.max_rounds" },
    created_at: "2026-01-01T00:00:00Z",
    ackable: false,
    meta: { edit_token: "tok-row" },
    ...over,
  } as AttentionItem;
}

test("a staged config item carries the row's own Accept/Reject affordance", async () => {
  await openWith(readsServing([attentionItem({})]));
  const [item] = lastInboxItems();
  assert.equal(item.inlineResolve, true, "the row settles its proposed setting");
  // The Settings navigation stays as the way to look before deciding.
  assert.equal(item.primaryKind, "navigate");
  assert.equal(item.primaryLabel, "Review");
  assert.equal((item.link as { kind: string }).kind, "settings");
});

test("Review opens Project fields by decoded name and sends other paths to Settings", async () => {
  await openWith(readsServing([]));
  recorded.executeCommand.length = 0;
  for (const path of ["research_question", '"research_question"', "conventions", "workflow.max_rounds"]) {
    await send({ type: "open-settings", path });
  }
  assert.deepEqual(recorded.executeCommand, [
    ["openphysics.openProject", "research_question"],
    ["openphysics.openProject", "research_question"],
    ["openphysics.openProject", "conventions"],
    ["openphysics.openSettings", "workflow.max_rounds"],
  ]);
});

test("the inbox resolves the served key by item id and forwards the clicked token", async () => {
  const servedKey = '"integration.uv_path"';
  const item = attentionItem({ deep_link: { kind: "settings", path: servedKey }, meta: { edit_token: "new-token" } });
  const calls: unknown[][] = [];
  const client = {
    ...readsServing([item]),
    resolvePendingConfigEdit: async (...args: unknown[]) => {
      calls.push(args);
      return { ok: false, errors: ["Edit changed."] };
    },
  };
  await openWith(client);
  await send({
    type: "resolve-config-edit", itemId: item.id, accept: false, editToken: "clicked-token",
    path: "workflow.max_rounds", paths: ["workflow.max_rounds"], requestId: "request",
  });
  assert.deepEqual(calls, [[false, "clicked-token", [servedKey]]]);
  const [error] = postsOfType("inbox-action-error");
  await send({ type: "inbox-action-error-placed", deliveryId: error.deliveryId, placed: true });
});

test("a settings link on an applied item cannot resolve a proposal", async (t) => {
  const item = attentionItem({ type: "config_agent_applied" });
  const resolvePendingConfigEdit = t.mock.fn(async () => ({ ok: true }));
  await openWith({
    ...readsServing([item]),
    resolvePendingConfigEdit,
  });
  await send({ type: "resolve-config-edit", itemId: item.id, accept: true, editToken: "tok-row", requestId: "request" });
  assert.equal(resolvePendingConfigEdit.mock.callCount(), 0);
  assert.deepEqual(postsOfType("config-resolve-ended"), [{ type: "config-resolve-ended", requestId: "request" }]);
  const [error] = postsOfType("inbox-action-error");
  await send({ type: "inbox-action-error-placed", deliveryId: error.deliveryId, placed: false });
});

test("missing and malformed proposal tokens show the row fallback without resolving", async (t) => {
  const item = attentionItem({});
  const resolvePendingConfigEdit = t.mock.fn(async () => ({ ok: true }));
  await openWith({
    ...readsServing([item]),
    resolvePendingConfigEdit,
  });
  for (const [index, editToken] of [undefined, null, "", 42].entries()) {
    const requestId = `request-${index}`;
    const message = { type: "resolve-config-edit", itemId: item.id, accept: false, requestId };
    await send(editToken === undefined ? message : { ...message, editToken });
    const error = postsOfType("inbox-action-error").at(-1)!;
    assert.equal(error.itemId, item.id);
    assert.equal(error.message, "Could not resolve the proposed change.");
    assert.deepEqual(postsOfType("config-resolve-ended").at(-1), { type: "config-resolve-ended", requestId });
    await send({ type: "inbox-action-error-placed", deliveryId: error.deliveryId, placed: true });
  }
  assert.equal(postsOfType("inbox-action-error").length, 4);
  assert.equal(resolvePendingConfigEdit.mock.callCount(), 0);
});

test("a refused staged-config resolve refreshes the inbox and leaves the error on its row after unlock", async (t) => {
  const item = attentionItem({});
  const refusal = "Edit changed.";
  const reads = readsServing([item]);
  const attention = t.mock.fn(reads.attention);
  const client = {
    ...reads,
    attention,
    resolvePendingConfigEdit: async () => ({ ok: false, errors: [refusal] }),
  };
  const { doc, posted, deliver } = await mountDashboard([item], client);
  const accept = doc.querySelector<HTMLButtonElement>('#inbox [data-act="accept"]')!;
  const before = recorded.posted.length;
  const readsBefore = attention.mock.callCount();
  accept.click();
  await send(posted.at(-1));
  assert.equal(attention.mock.callCount(), readsBefore + 1);
  const replies = recorded.posted.slice(before) as Record<string, unknown>[];
  assert.deepEqual(replies.map(message => message.type), ["inbox", "inbox-action-error", "config-resolve-ended"]);
  for (const reply of replies.slice(0, 2)) deliver(reply);
  assert.equal(accept.disabled, true);
  assert.equal(doc.querySelector("[data-inbox-error]")!.textContent, refusal);
  await send(posted.at(-1));
  deliver(replies[2]);
  assert.equal(accept.disabled, false);
  assert.equal(doc.querySelector("[data-inbox-error]")!.textContent, refusal);
});

test("a refusal shows as a warning when the reloaded inbox drops the staged row", async () => {
  const item = attentionItem({ meta: { edit_token: "tok-row" } });
  const refusal = "No pending config edit to resolve.";
  let pending = true;
  let reads = 0;
  const client = {
    ...emptyReads,
    attention: async () => {
      reads += 1;
      return {
        items: pending ? [item] : [],
        counts_by_tier: {},
        total: pending ? 1 : 0,
        top_tier: pending ? 2 : null,
        generated_at: "",
      };
    },
    resolvePendingConfigEdit: async () => ({ ok: false, errors: [refusal] }),
  };
  const { doc, posted, deliver } = await mountDashboard([item], client);
  const row = doc.querySelector(`.inbox-row[data-id="${item.id}"]`)!;
  const before = reads;
  const postsBefore = recorded.posted.length;
  pending = false;
  (row.querySelector('[data-act="reject"]') as HTMLButtonElement).click();
  await send(posted.find((message) => message.type === "resolve-config-edit"));
  for (const message of recorded.posted.slice(postsBefore)) deliver(message);

  assert.equal(reads, before + 1, "the refusal is followed by a read of the inbox");
  assert.deepEqual(lastInboxItems(), []);
  assert.ok(row.closest('[data-leaving="1"]'));
  assert.deepEqual(recorded.showWarningMessage, [[refusal]]);
  assert.deepEqual(postsOfType("inbox-action-error"), []);
});

// ---- inbox: refused dispatches -----------------------------------------------

const refusedDispatchMeta = {
  target_id: "t1",
  revision: 3,
  role_set: "coder--writer",
  refusal_id: "refusal-1",
  retires: ["brief-1", "brief-2"],
};

function refusedDispatchItem(retires = refusedDispatchMeta.retires): AttentionItem {
  return attentionItem({
    id: "loop_dispatch:refusal-1",
    tier: 1,
    type: "loop_dispatch",
    title: "Allow a change to the review loop on Ward identity?",
    body: "Change the review loop on revision 3 by allowing a dispatch to 'coder--writer'?",
    deep_link: { kind: "target", target_id: "t1" },
    meta: { ...refusedDispatchMeta, core: ["calculator"], retires },
  });
}

test("the refused dispatch row draws Allow beside its target link", async () => {
  const item = refusedDispatchItem();
  const { doc } = await mountDashboard([item], {
    ...readsServingTarget(),
    attention: readsServing([item]).attention,
  });
  const [model] = lastInboxItems();
  const row = doc.querySelector(`.inbox-row[data-id="${item.id}"]`)!;
  assert.ok(row, "the loop_dispatch row rendered");
  assert.deepEqual(
    [...row.querySelectorAll("button.linklike")].map((button) => button.textContent),
    [item.title, "Allow", "Open"],
  );
  assert.deepEqual(model.loopDispatch, refusedDispatchMeta);
  assert.equal(model.primaryKind, "navigate");
  assert.equal((model.link as { kind: string }).kind, "target");
  assert.equal((model.link as { targetId: string }).targetId, "t1");
});

test("confirming the clicked dispatch allows that refusal and redraws the inbox", async () => {
  const item = refusedDispatchItem();
  const target = { label: "Ward identity", revision: 4 };
  const calls: unknown[] = [];
  let pending = true;
  const { doc, posted, deliver } = await mountDashboard([item], {
    ...readsServingTarget(target),
    attention: async () => {
      calls.push("attention");
      return { items: pending ? [item] : [] };
    },
    blessDispatch: async (targetId: string, refusalId: string) => {
      assert.equal(recorded.showWarningMessage.length, 1);
      calls.push([targetId, refusalId]);
      pending = false;
      return { ok: true, refusal_id: refusalId, role_set: refusedDispatchMeta.role_set, revision: 3 };
    },
  });
  const row = doc.querySelector(`.inbox-row[data-id="${item.id}"]`)!;
  const allow = row.querySelector<HTMLButtonElement>('[data-act="bless-dispatch"]')!;
  assert.ok(allow, "the Allow button rendered");
  allow.click();
  assert.deepEqual(posted.at(-1), {
    type: "bless-dispatch", itemId: item.id, request: refusedDispatchMeta,
  });

  responses.showWarningMessage.push("Allow");
  const postsBefore = recorded.posted.length;
  await send(posted.at(-1));
  for (const message of recorded.posted.slice(postsBefore)) deliver(message);

  assert.deepEqual(recorded.showWarningMessage, [[
    'Change the review loop on revision 3 of "Ward identity" by allowing a dispatch to "coder--writer"? '
    + "If the brief for this dispatch is written, it will retire brief-1, brief-2.",
    { modal: true },
    "Allow",
  ]]);
  assert.deepEqual(calls, ["attention", ["t1", "refusal-1"], "attention"]);
  assert.deepEqual(lastInboxItems(), []);
  assert.ok(row.closest('[data-leaving="1"]'));
});

test("dismissing the dispatch confirmation sends no write", async () => {
  const item = refusedDispatchItem([]);
  let writes = 0;
  await openWith({
    ...readsServing([item]),
    blessDispatch: async () => { writes += 1; },
  });

  await send({ type: "bless-dispatch", itemId: item.id, request: item.meta });

  assert.deepEqual(recorded.showWarningMessage, [[
    'Change the review loop on revision 3 of "t1" by allowing a dispatch to "coder--writer"?',
    { modal: true },
    "Allow",
  ]]);
  assert.equal(writes, 0);
  assert.equal(postsOfType("inbox").length, 1);
});

for (const refusal of [
  { stillListed: true, errors: [] },
  { stillListed: true, errors: [{ message: "This dispatch request is unknown." }] },
  { stillListed: false, errors: [{ message: "This dispatch request has expired." }] },
]) {
  const surface = refusal.stillListed ? "on the row" : "as a warning";
  const detail = refusal.errors.length ? "the daemon's sentence" : "the fallback sentence";
  test(`a dispatch refusal shows ${detail} ${surface}`, async () => {
    const item = refusedDispatchItem();
    let reads = 0;
    const { doc, deliver, posted } = await mountDashboard([item], {
      ...emptyReads,
      attention: async () => ({ items: ++reads === 1 || refusal.stillListed ? [item] : [] }),
      blessDispatch: async () => ({ ok: false, errors: refusal.errors }),
    });
    responses.showWarningMessage.push("Allow");
    const postsBefore = recorded.posted.length;
    await send({ type: "bless-dispatch", itemId: item.id, request: item.meta });
    for (const message of recorded.posted.slice(postsBefore)) deliver(message);

    assert.equal(reads, 2, "a refusal also reads attention again");
    const expected = refusal.errors[0]?.message ?? "Could not allow the dispatch.";
    if (refusal.stillListed) {
      const [error] = postsOfType("inbox-action-error");
      assert.equal(error.itemId, item.id);
      assert.equal(error.message, expected);
      assert.equal(doc.querySelector("[data-inbox-error]")?.textContent, expected);
      const receipt = posted.at(-1);
      assert.deepEqual(receipt, {
        type: "inbox-action-error-placed", deliveryId: error.deliveryId, placed: true,
      });
      await send(receipt);
      assert.equal(recorded.showWarningMessage.length, 1);
    } else {
      assert.deepEqual(lastInboxItems(), []);
      assert.deepEqual(postsOfType("inbox-action-error"), []);
      assert.deepEqual(recorded.showWarningMessage.at(-1), [expected]);
    }
  });
}

function deferredAnswer<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((answer) => { resolve = answer; });
  return { promise, resolve };
}

async function mountLiveDispatch(
  attention: () => AttentionItem[] | Promise<AttentionItem[]>,
  bless: () => unknown = () => ({ ok: true }),
) {
  const events = new TypedEventRegistry();
  const writes: unknown[] = [];
  const page = await mountDashboard([], {
    ...emptyReads,
    attention: async () => ({ items: await attention() }),
    blessDispatch: async (...args: unknown[]) => {
      writes.push(args);
      return bless();
    },
  }, undefined, undefined, events);
  let delivered = recorded.posted.length;
  let received = 0;
  return {
    ...page,
    writes,
    async changed() {
      events.dispatch("attention_changed", { revision: 2 });
      await settle();
    },
    async sync() {
      for (const message of recorded.posted.slice(delivered)) page.deliver(message);
      delivered = recorded.posted.length;
      const messages = page.posted.slice(received);
      received = page.posted.length;
      for (const message of messages) {
        if (message.type === "inbox-action-error-placed") await send(message);
      }
    },
    allow(id: string) {
      const row = [...page.doc.querySelectorAll(".inbox-row")].find((row) =>
        row.getAttribute("data-id") === id && !row.closest('[data-leaving="1"]'));
      return row?.querySelector<HTMLButtonElement>('[data-act="bless-dispatch"]') ?? null;
    },
    click(button: HTMLButtonElement) {
      const before = page.posted.length;
      button.click();
      return page.posted.slice(before).find((message) => message.type === "bless-dispatch");
    },
  };
}

for (const timing of ["before the modal", "during the modal"]) {
  test(`a dispatch changed ${timing} needs fresh confirmation`, async () => {
    const item = refusedDispatchItem();
    let items = [item];
    const page = await mountLiveDispatch(() => items);
    const click = page.click(page.allow(item.id)!);
    assert.ok(click);
    const confirm = deferredAnswer<string>();
    responses.showWarningMessage.push(confirm.promise);
    const prompting = timing === "during the modal" ? send(click) : null;
    await settle();
    assert.equal(recorded.showWarningMessage.length, prompting ? 1 : 0);

    items = [refusedDispatchItem(["brief-new"])];
    await page.changed();
    await page.sync();
    const inboxPosts = postsOfType("inbox").length;
    confirm.resolve("Allow");
    await (prompting ?? send(click));

    assert.equal(recorded.showWarningMessage.length, prompting ? 1 : 0);
    assert.deepEqual(page.writes, []);
    assert.ok(postsOfType("inbox").length > inboxPosts, "the current item is redrawn");
  });
}

test("an older attention read cannot restore a dispatch settled by a later read", async () => {
  const item = refusedDispatchItem();
  const stale = deferredAnswer<AttentionItem[]>();
  let reads = 0;
  const page = await mountLiveDispatch(() => {
    reads++;
    return reads === 1 ? [item] : reads === 2 ? stale.promise : [];
  });
  await page.changed();
  responses.showWarningMessage.push("Allow");
  await send(page.click(page.allow(item.id)!));
  assert.deepEqual(lastInboxItems(), []);

  stale.resolve([item]);
  await settle();
  await page.sync();
  assert.deepEqual(lastInboxItems(), []);
  assert.equal(page.allow(item.id), null);
});

for (const hiddenBy of ["tier cap", "missing error mount"]) {
  test(`an inbox refusal warns when the row cannot show it due to ${hiddenBy}`, async () => {
    const item = refusedDispatchItem();
    const blockers = Array.from({ length: 5 }, (_, i) =>
      attentionItem({ id: `target_draft:${i}`, type: "target_draft", tier: 1 }));
    let items = [item];
    const sentence = "This dispatch request has expired.";
    const page = await mountLiveDispatch(() => items, () => {
      items = hiddenBy === "tier cap" ? [...blockers, item] : [{ ...item, meta: {} }];
      return { ok: false, errors: [{ message: sentence }] };
    });
    responses.showWarningMessage.push("Allow");
    await send(page.click(page.allow(item.id)!));
    await page.sync();
    assert.deepEqual(recorded.showWarningMessage.slice(1), [[sentence]]);
    assert.equal(page.posted.at(-1)?.placed, false);
  });
}

test("a dispatch row allows one in-flight write and takes no clicks while leaving", async () => {
  const item = refusedDispatchItem();
  const written = deferredAnswer<{ ok: boolean }>();
  let items = [item];
  const page = await mountLiveDispatch(() => items, () => written.promise);
  const allow = page.allow(item.id)!;
  responses.showWarningMessage.push("Allow", "Allow");
  const action = send(page.click(allow));
  await settle();
  assert.equal(page.writes.length, 1);
  const second = send(page.click(allow));
  await settle();
  const modalsDuringWrite = recorded.showWarningMessage.length;

  items = [];
  await page.changed();
  await page.sync();
  assert.ok(allow.closest('[data-leaving="1"]'));
  const leavingClick = page.click(allow);
  written.resolve({ ok: true });
  await Promise.all([action, second]);
  assert.deepEqual({ modalsDuringWrite, writes: page.writes.length, leavingClick }, {
    modalsDuringWrite: 1, writes: 1, leavingClick: undefined,
  });
});

test("an inconsistent refusal ID has no Allow and an ID with quotes can be clicked", async () => {
  const item = refusedDispatchItem();
  const inconsistent = { ...item, id: "loop_dispatch:different" };
  const quoted = {
    ...item, id: 'loop_dispatch:refusal-"quoted',
    meta: { ...item.meta, refusal_id: 'refusal-"quoted' },
  };
  const page = await mountLiveDispatch(() => [inconsistent, quoted]);
  assert.equal(page.allow(inconsistent.id), null);
  responses.showWarningMessage.push("Allow");
  const click = page.click(page.allow(quoted.id)!);
  assert.ok(click);
  await send(click);
  assert.deepEqual(page.writes, [["t1", 'refusal-"quoted']]);
});

test("a dispatch with no board target has no Open action", async () => {
  const item = refusedDispatchItem();
  const { doc } = await mountDashboard([item]);
  assert.ok(doc.querySelector('[data-act="bless-dispatch"]'));
  assert.equal(doc.querySelector('.inbox-row [data-act="primary"]'), null);
});

test("an applied-config digest arrives as an ackable FYI with the settings link", async () => {
  // The daemon's digest item, verbatim in the shape it lands in.
  const digest = attentionItem({
    id: "config_agent_applied:3",
    tier: 4,
    type: "config_agent_applied",
    title: "An agent changed 3 settings",
    body: "review.repair_mode, summaries.pending_closure_display_cap, workflow.loop_cap",
    ackable: true,
    meta: {
      paths: ["review.repair_mode", "summaries.pending_closure_display_cap", "workflow.loop_cap"],
      change_count: 3,
    },
  });
  await openWith(readsServing([digest]));
  const [item] = lastInboxItems();

  assert.equal(item.icon, "⚙");
  assert.equal(item.primaryKind, "navigate");
  assert.equal((item.link as { kind: string }).kind, "settings");
  // ackable + non-confirm is what makes `inboxRowHtml` render the dismiss ✕.
  assert.equal(item.ackable, true);
  assert.notEqual(item.primaryKind, "confirm");
  // Nothing is staged, so no Accept/Reject grows on an already-applied change.
  assert.equal(item.inlineResolve, false);
});

// ---- inbox: the standing version-mismatch row --------------------------------

const STALE_BACKEND: BackendVersionState = {
  status: "update",
  installedVersion: "0.1.11",
  bundledVersion: "0.1.12",
};

const MATCHED_BACKEND: BackendVersionState = {
  status: "healthy",
  installedVersion: "0.1.12",
  bundledVersion: "0.1.12",
};

test("a stale backend stands a version-mismatch row up in the inbox the daemon served", async () => {
  await openWith(readsServing([]), STALE_BACKEND);
  const [item] = lastInboxItems();

  assert.equal(item.id, "backend:version-mismatch");
  assert.equal(item.icon, "↻");
  assert.equal(item.primaryKind, "upgrade");
  assert.equal(item.primaryLabel, "Upgrade");
  // Not ackable, so `inboxRowHtml` grows no dismiss ✕: the row is a condition,
  // and the only way out of it is the upgrade.
  assert.equal(item.ackable, false);
});

test("the mismatch row stands even when the engine that would serve it is unreachable", async () => {
  resetVscodeMock();
  const panel = new DashboardPanel(makeDeps(false, undefined, STALE_BACKEND), registry);
  await panel.open();
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });

  const [item] = lastInboxItems();
  assert.equal(item.id, "backend:version-mismatch");
});

test("agreeing versions leave the inbox exactly as the daemon served it", async () => {
  // Notes read: the unread nudge a landed upgrade raises has its own tests below.
  const { deps } = readNotesDeps("0.1.12");
  await openDeps(deps);
  assert.deepEqual(lastInboxItems(), []);
});

test("the row clears itself when a backend-state change puts the versions back in step", async () => {
  resetVscodeMock();
  let versions: BackendVersionState | undefined = STALE_BACKEND;
  const { deps } = readNotesDeps("0.1.12");
  const panel = new DashboardPanel(
    { ...deps, getBackendVersionState: () => versions },
    registry
  );
  await panel.open();
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  assert.equal(lastInboxItems().length, 1, "the mismatch row is standing");

  versions = MATCHED_BACKEND;
  panel.notifyBackendStateChanged();

  assert.deepEqual(lastInboxItems(), [], "the upgrade landing is what removes it — no ack");
});

test("the host answers the row's Upgrade by running the backend setup command", async () => {
  await openWith(readsServing([]), STALE_BACKEND);
  await send({ type: "upgrade-backend" });

  const call = recorded.executeCommand.find((entry) => entry[0] === "openphysics.setupBackend");
  assert.ok(
    call,
    `the upgrade reached setupBackend; got ${JSON.stringify(recorded.executeCommand)}`
  );
  assert.deepEqual(
    call![1],
    { onlyIfOutdated: true },
    "the row shares its upgrade with the activation toast, so the press only stands while the mismatch does"
  );
});

// ---- inbox: the release-notes nudge ----------------------------------------------

/** Deps over a healthy backend, with `seen` as the version whose notes this
 *  user has read (undefined: none recorded). */
function readNotesDeps(
  seen: string | undefined,
  client: Record<string, unknown> = readsServing([])
): { deps: WorkflowPanelDeps; memento: vscode.Memento } {
  const deps = makeDeps(false, client, MATCHED_BACKEND);
  const memento = makeMemento();
  if (seen) {
    void memento.update(RELEASE_NOTES_SEEN_KEY, seen);
  }
  deps.context = { ...deps.context, globalState: memento } as unknown as vscode.ExtensionContext;
  return { deps, memento };
}

async function openDeps(deps: WorkflowPanelDeps): Promise<DashboardPanel> {
  resetVscodeMock();
  const panel = new DashboardPanel(deps, registry);
  await panel.open();
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  return panel;
}

test("a landed upgrade with unread notes stands the release-notes row up as an ackable FYI", async () => {
  const { deps } = readNotesDeps(undefined);
  await openDeps(deps);

  const [row] = lastInboxItems();
  assert.equal(row.id, "backend:release-notes");
  assert.equal(row.tier, 4);
  assert.equal(row.icon, "✦");
  assert.equal(row.primaryLabel, "Read");
  assert.equal(row.primaryKind, "release_notes");
  assert.equal(row.ackable, true);
});

test("notes already read leave the inbox exactly as the daemon served it", async () => {
  const { deps } = readNotesDeps("0.1.12");
  await openDeps(deps);
  assert.deepEqual(lastInboxItems(), []);
});

test("a stale backend carries the mismatch row and not the nudge: the notes describe the version not yet installed", async () => {
  await openWith(readsServing([]), STALE_BACKEND);
  assert.deepEqual(lastInboxItems().map((row) => row.id), ["backend:version-mismatch"]);
});

test("the host answers the row's Read by running the release-notes command", async () => {
  const { deps } = readNotesDeps(undefined);
  await openDeps(deps);
  await send({ type: "open-release-notes" });
  assert.ok(
    recorded.executeCommand.some((entry) => entry[0] === "openphysics.showReleaseNotes"),
    `the Read reached the command; got ${JSON.stringify(recorded.executeCommand)}`
  );
});

test("dismissing the row records the version as read and never reaches the daemon's ack-set", async () => {
  let daemonAcks = 0;
  const { deps, memento } = readNotesDeps(undefined, {
    ...readsServing([]),
    ackAttentionItem: async () => { daemonAcks += 1; },
  });
  await openDeps(deps);
  assert.equal(lastInboxItems().length, 1, "the nudge is standing");

  await send({ type: "ack-attention", itemId: "backend:release-notes" });

  assert.equal(memento.get(RELEASE_NOTES_SEEN_KEY), "0.1.12");
  assert.deepEqual(lastInboxItems(), [], "recording the version is what retires the row");
  assert.equal(daemonAcks, 0, "a frontend-composed row has no daemon ack to send");
});

// ---- inbox: skill-invocation chips ---------------------------------------------

test("an inbox body ships raw, split into its runs and its skill invocations", async () => {
  const item = attentionItem({
    id: "first_run:1",
    type: "first_run",
    title: "Start here",
    body: "Run $openphysics-assistant in your agent chat.",
  });
  await openWith(readsServing([item]));
  const [model] = lastInboxItems();

  assert.equal(model.body, "Run $openphysics-assistant in your agent chat.");
  assert.deepEqual(model.bodySegments, [
    { text: "Run ", token: false },
    { text: "$openphysics-assistant", token: true },
    { text: " in your agent chat.", token: false },
  ]);
});

test("an inbox title is split the same way, so two invocations never read as one math span", async () => {
  const item = attentionItem({
    id: "first_run:1",
    type: "first_run",
    title: "Next steps — start a thread with $openphysics-assistant or $openphysics-orchestrator",
    body: "Run $openphysics-assistant.",
  });
  await openWith(readsServing([item]));
  const [model] = lastInboxItems();

  assert.deepEqual(model.titleSegments, [
    { text: "Next steps — start a thread with ", token: false },
    { text: "$openphysics-assistant", token: true },
    { text: " or ", token: false },
    { text: "$openphysics-orchestrator", token: true },
  ]);
});

test("a body with no invocation ships as one plain run", async () => {
  const item = attentionItem({ id: "flag:1", type: "flag", body: "A <b>flag</b> needs you." });
  await openWith(readsServing([item]));
  const [model] = lastInboxItems();

  assert.deepEqual(model.bodySegments, [{ text: "A <b>flag</b> needs you.", token: false }]);
});

test("a chip click copies the token host-side and confirms back to the chip", async () => {
  await openWith(readsServing([]));
  await send({ type: "copy-skill-token", token: "$openphysics-assistant" });

  assert.deepEqual(recorded.clipboardWrites, ["$openphysics-assistant"]);
  const confirmations = postsOfType("skill-token-copied");
  assert.equal(confirmations.length, 1, "the chip is told the copy landed");
  assert.equal(confirmations[0].token, "$openphysics-assistant");
});

test("an empty copy request touches neither clipboard nor chip", async () => {
  await openWith(readsServing([]));
  await send({ type: "copy-skill-token", token: "" });

  assert.deepEqual(recorded.clipboardWrites, []);
  assert.equal(postsOfType("skill-token-copied").length, 0);
});

// ---- inbox: the hook-approval blocker ------------------------------------------


function hookBlocker(): AttentionItem {
  return attentionItem({
    id: "codex_hook_not_firing",
    tier: 1,
    type: "codex_hook_not_firing",
    title: "Approve the OpenPhysics hooks in Codex",
    body: "Codex has no approval on record for the OpenPhysics hooks.",
    deep_link: { kind: "readiness", check_id: "hook_trust" },
  });
}

test("the hooks blocker offers a recheck, and nothing that leaves the editor", async () => {
  await openWith(readsServing([hookBlocker()]), undefined, { provider: "codex" });
  const [item] = lastInboxItems();

  // Nothing in this editor can approve a hook, so the action is to look again;
  // the approval itself is written in Codex's own settings.
  assert.equal(item.primaryLabel, "Recheck");
  assert.equal(item.primaryKind, "recheck");
  assert.equal(Object.hasOwn(item, "hooksSettings"), false);
});

test("the collision item keeps its route to the attribution panel", async () => {
  // It shares kind:"readiness" and the check id with the blocker above, and its
  // remedies — release a stale claim, assert serial dispatch — are in-editor.
  const overlap = attentionItem({
    id: "idless_brief_overlap",
    tier: 1,
    type: "idless_brief_overlap",
    title: "Subagent work can't be told apart",
    deep_link: { kind: "readiness", check_id: "hook_approval" },
  });
  const { doc, posted, close } = await mountDashboard([overlap], undefined, undefined, {
    provider: "codex",
  });
  const row = doc.querySelector('.inbox-row[data-id="idless_brief_overlap"]')!;

  posted.length = 0;
  (row.querySelector('[data-act="primary"]') as HTMLButtonElement).click();
  assert.deepEqual(posted, [{ type: "open-attribution" }]);
  close();
});

test("a blocking check's Resolve opens the Readiness list on that check", async () => {
  const blocking = attentionItem({
    id: "readiness_blocking:mcp_routing",
    tier: 1,
    type: "readiness_blocking",
    title: "MCP routing needs attention",
    deep_link: { kind: "readiness", check_id: "mcp_routing" },
  });
  const { doc, posted, close } = await mountDashboard([blocking], undefined, undefined, {
    provider: "codex",
  });
  const row = doc.querySelector('.inbox-row[data-id="readiness_blocking:mcp_routing"]')!;
  const primary = row.querySelector('[data-act="primary"]') as HTMLButtonElement;
  assert.equal(primary.textContent, "Resolve");

  posted.length = 0;
  primary.click();
  assert.deepEqual(posted, [{ type: "open-readiness", checkId: "mcp_routing" }]);

  recorded.executeCommand.length = 0;
  await send(posted[0]);
  assert.deepEqual(recorded.executeCommand, [
    ["openphysics.openSettings", { group: "readiness", checkId: "mcp_routing" }],
  ]);
  close();
});

test("an open-readiness message whose check is no string opens the Readiness group alone", async () => {
  await openWith(readsServing([]));
  recorded.executeCommand.length = 0;
  await send({ type: "open-readiness", checkId: 7 });
  assert.deepEqual(recorded.executeCommand, [["openphysics.openSettings", { group: "readiness" }]]);
});

test("a mounted hooks blocker rechecks from its own row", async () => {
  const { doc, posted, close } = await mountDashboard([hookBlocker()], undefined, undefined, {
    provider: "codex",
  });
  const row = doc.querySelector('.inbox-row[data-id="codex_hook_not_firing"]')!;

  posted.length = 0;
  (row.querySelector('[data-act="primary"]') as HTMLButtonElement).click();
  assert.deepEqual(posted, [{ type: "recheck-attention", itemId: "codex_hook_not_firing" }]);
  close();
});

test("a recheck that still finds the blocker says so on the row", async () => {
  await openWith(readsServing([hookBlocker()]), undefined, { provider: "codex" });

  await send({ type: "recheck-attention", itemId: "codex_hook_not_firing" });

  const errors = postsOfType("inbox-action-error");
  assert.equal(errors.length, 1);
  assert.equal(errors[0].itemId, "codex_hook_not_firing");
  assert.match(String(errors[0].message), /Still no approval on record/);
  // Posted after the refreshed list, so the re-render does not wipe it.
  const order = recorded.posted.map((m) => (m as { type?: string }).type);
  assert.ok(order.lastIndexOf("inbox") < order.lastIndexOf("inbox-action-error"));
});

test("a recheck that finds the blocker gone refreshes the list and stays quiet", async () => {
  let served: AttentionItem[] = [hookBlocker()];
  await openWith(
    {
      ...emptyReads,
      attention: async () => ({
        items: served,
        counts_by_tier: {},
        total: served.length,
        top_tier: served.length ? 1 : null,
        generated_at: "",
      }),
    },
    undefined,
    { provider: "codex" },
  );
  assert.equal(lastInboxItems().length, 1);

  // The user approved in Codex: the config's identity moved, so the daemon
  // re-derived and the item is gone.
  served = [];
  await send({ type: "recheck-attention", itemId: "codex_hook_not_firing" });

  assert.deepEqual(lastInboxItems(), []);
  assert.equal(postsOfType("inbox-action-error").length, 0);
});

// ---- the board reloads off the store after a write ----------------------------

/** One recorded client call, stamped with how many messages the panel had
 *  posted when it was made — enough to order a read against a post. */
interface ClientCall {
  op: string;
  postedCount: number;
}

/** A client whose target row is live state: the write commits synchronously and
 *  the very next read sees it, as the store's own transaction does. `log` records
 *  the read/write order so a test can assert the reload happened *after* the
 *  write rather than merely at some point. */
function committingTargetClient(log: ClientCall[]) {
  let stored = targetRow({ state: "ready", label: "Old label" });
  return {
    ...emptyReads,
    listTargets: async () => {
      log.push({ op: "listTargets", postedCount: recorded.posted.length });
      return [{ ...stored }];
    },
    postTargetUpdate: async (_id: string, payload: Record<string, unknown>) => {
      log.push({ op: "postTargetUpdate", postedCount: recorded.posted.length });
      stored = { ...stored, ...payload } as TargetRow;
      return { ok: true as const, target: { ...stored } } as unknown as TargetEnvelope;
    },
  };
}

/** Index in `recorded.posted` of the last `targets` message. */
function lastTargetsPostIndex(): number {
  for (let i = recorded.posted.length - 1; i >= 0; i -= 1) {
    if ((recorded.posted[i] as { type?: string })?.type === "targets") {
      return i;
    }
  }
  return -1;
}

test("a smart-field save reloads the targets before the board is re-posted", async () => {
  const log: ClientCall[] = [];
  await openWith(committingTargetClient(log));
  log.length = 0;

  await send({
    type: "smartfield:save",
    fieldId: "target:t1:label",
    value: "New label",
    baseRevision: null,
  });

  assert.deepEqual(
    log.map((call) => call.op),
    ["postTargetUpdate", "listTargets"],
  );
  assert.equal(lastCard("t1")?.label, "New label");
});

test("a nodes_changed event reloads the targets before it posts them", async () => {
  const log: ClientCall[] = [];
  const events = new TypedEventRegistry();
  await openWith(committingTargetClient(log), undefined, undefined, events);
  const postsBefore = postsOfType("targets").length;
  log.length = 0;

  events.dispatch("nodes_changed", { revision: 2 });
  // The branch's reloads are fire-and-forget promises; let them settle.
  await new Promise((resolve) => setTimeout(resolve, 0));

  assert.ok(
    postsOfType("targets").length > postsBefore,
    "the branch posted a targets message",
  );
  const postIndex = lastTargetsPostIndex();
  assert.ok(
    log.some((call) => call.op === "listTargets" && call.postedCount <= postIndex),
    "a listTargets call preceded the targets post",
  );
});

// ---- inbox rows, mounted -------------------------------------------------------

/** The windows mounted by the test now running, each closed when it ends:
 *  the dashboard script arms a liveness interval that would otherwise hold
 *  the test runner open, so a test whose assertion fails before its own
 *  `close()` would hold the runner until its timeout. */
const mountedWindows: Array<{ close: () => void }> = [];

afterEach(() => {
  for (const window of mountedWindows.splice(0)) {
    window.close();
  }
});

/** Mount the panel's own HTML and run its inline scripts against it, so the
 *  markup and the runtime that binds it are exercised as a pair. The window
 *  is closed when the test ends; a test may `close()` it sooner. */
async function mountDashboard(
  items: AttentionItem[],
  client?: Record<string, unknown>,
  versions?: BackendVersionState,
  harness?: Harness,
  events?: TypedEventRegistry
) {
  const panel = await openWith(client ?? readsServing(items), versions, harness, events);
  const html = String(recorded.webviewPanels.at(-1)!.webview.html);
  const dom = new JSDOM(html, { runScripts: "outside-only" });
  mountedWindows.push(dom.window);
  const posted: Array<Record<string, unknown>> = [];
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: (m: unknown) => posted.push({ ...(m as Record<string, unknown>) }),
    getState: () => undefined,
    setState: () => undefined,
  });
  installSmartFieldRuntime(dom);
  installKatexStub(dom);
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent && script.textContent.trim()) {
      dom.window.eval(script.textContent);
    }
  }
  const deliver = (data: unknown): void => {
    dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data }));
  };
  // Hand the mounted webview the same inbox the host just posted to it.
  deliver(postsOfType("inbox").at(-1));
  return {
    panel,
    dom,
    doc: dom.window.document,
    posted,
    deliver,
    close: () => dom.window.close(),
  };
}

test("the window a test left open is closed once that test has ended", async (t) => {
  let opened: JSDOM | undefined;
  try {
    await t.test("mount without closing", async () => {
      ({ dom: opened } = await mountDashboard([attentionItem({})]));
    });
    assert.ok(opened);
    assert.equal(opened.window.document, undefined);
  } finally {
    opened?.window.close();
  }
});

test("a mounted staged-config row settles from its own Accept and Reject buttons, naming the edit it shows", async () => {
  const { doc, posted, deliver } = await mountDashboard([attentionItem({})]);
  const row = doc.querySelector('.inbox-row[data-id="config_pending_edit:1"]')!;
  assert.ok(row, "the staged-config row rendered");

  posted.length = 0;
  (row.querySelector('[data-act="accept"]') as HTMLButtonElement).click();
  const acceptRequestId = posted[0].requestId;
  assert.equal(typeof acceptRequestId, "string");
  deliver({ type: "config-resolve-ended", requestId: acceptRequestId });
  (row.querySelector('[data-act="reject"]') as HTMLButtonElement).click();
  const rejectRequestId = posted[1].requestId;
  assert.equal(typeof rejectRequestId, "string");
  assert.notEqual(rejectRequestId, acceptRequestId);
  assert.deepEqual(posted, [
    { type: "resolve-config-edit", itemId: "config_pending_edit:1", accept: true, editToken: "tok-row", requestId: acceptRequestId },
    { type: "resolve-config-edit", itemId: "config_pending_edit:1", accept: false, editToken: "tok-row", requestId: rejectRequestId },
  ]);

  // The Settings navigation survives alongside them.
  posted.length = 0;
  (row.querySelector('[data-act="primary"]') as HTMLButtonElement).click();
  assert.deepEqual(posted, [{ type: "open-settings", path: "workflow.max_rounds" }]);
});

function twoStagedSettings(): AttentionItem[] {
  return [
    attentionItem({}),
    attentionItem({
      id: "config_pending_edit:integration.uv_path",
      title: "Proposed setting change: integration.uv_path → /bin/uv",
      deep_link: { kind: "settings", path: "integration.uv_path" },
    }),
  ];
}

/** The text and hover text of a mounted row's Accept and Reject. */
function resolveButtons(row: Element): Array<[string | null, string | null]> {
  return ["accept", "reject"].map((act) => {
    const button = row.querySelector(`[data-act="${act}"]`)!;
    return [button.textContent, button.getAttribute("title")];
  });
}

test("two proposed settings each offer Accept and Reject and a click settles only its row", async (t) => {
  const items = twoStagedSettings();
  let pending = items;
  const resolvePendingConfigEdit = t.mock.fn(async (_accept: boolean, _token: string, paths: string[]) => {
    pending = pending.filter(item => !paths.includes(item.deep_link!.path!));
    return { ok: true };
  });
  const { doc, posted, deliver } = await mountDashboard(items, {
    ...emptyReads,
    attention: () => readsServing(pending).attention(),
    resolvePendingConfigEdit,
  });
  for (const item of items) {
    const row = doc.querySelector(`.inbox-row[data-id="${item.id}"]`)!;
    assert.deepEqual(resolveButtons(row), [
      ["Accept", "Apply this proposed change"],
      ["Reject", "Discard this proposed change"],
    ]);
  }
  const before = recorded.posted.length;
  doc.querySelector<HTMLButtonElement>('.inbox-row[data-id="config_pending_edit:integration.uv_path"] [data-act="accept"]')!.click();
  await send(posted.at(-1));
  assert.deepEqual(resolvePendingConfigEdit.mock.calls.map(call => call.arguments), [[true, "tok-row", ["integration.uv_path"]]]);
  for (const message of recorded.posted.slice(before)) deliver(message);
  assert.deepEqual(lastInboxItems().map(item => item.id), [items[0].id]);
  assert.equal(doc.querySelector<HTMLButtonElement>('.inbox-row[data-id="config_pending_edit:1"] [data-act="accept"]')!.disabled, false);
  assert.deepEqual(postsOfType("inbox-action-error"), []);
});

test("a resolve locks every proposal button across inbox draws until its own request ends", async () => {
  const items = twoStagedSettings();
  const { doc, posted, deliver } = await mountDashboard(items);
  const frame = postsOfType("inbox").at(-1)!;
  const buttons = () => [...doc.querySelectorAll<HTMLButtonElement>('#inbox [data-act="accept"], #inbox [data-act="reject"]')];
  const checkLock = (disabled: boolean) => assert.deepEqual(buttons().map(button => button.disabled), Array(4).fill(disabled));
  checkLock(false);
  const firstButton = buttons()[0];
  firstButton.click();
  const requestId = posted.at(-1)!.requestId;
  checkLock(true);
  const postsBefore = posted.length;
  buttons()[3].click();
  assert.equal(posted.length, postsBefore);

  deliver({ ...frame, items: lastInboxItems().map(item => ({ ...item, editToken: "next-token" })) });
  assert.notEqual(buttons()[0], firstButton, "the redraw replaced the buttons");
  checkLock(true);

  const secondPage = await mountDashboard(items);
  secondPage.doc.querySelector<HTMLButtonElement>('#inbox [data-act="accept"]')!.click();
  const otherRequestId = secondPage.posted.at(-1)!.requestId;
  assert.notEqual(otherRequestId, requestId);
  deliver({ type: "config-resolve-ended", requestId: otherRequestId });
  checkLock(true);
  deliver({ type: "config-resolve-ended" });
  checkLock(true);
  deliver({ type: "config-resolve-ended", requestId });
  checkLock(false);
});

test("a disconnected resolve shows the row fallback and unlocks the buttons", async (t) => {
  const item = attentionItem({});
  const resolvePendingConfigEdit = t.mock.fn(async () => ({ ok: true }));
  const client = { ...readsServing([item]), resolvePendingConfigEdit };
  let connected = true;
  const { doc, posted, deliver } = await mountDashboard([item], client, undefined, {
    clientProvider: async () => connected ? client as never : undefined,
  });
  connected = false;
  const accept = doc.querySelector<HTMLButtonElement>('#inbox [data-act="accept"]')!;
  const before = recorded.posted.length;
  accept.click();
  const click = posted.at(-1)!;
  assert.equal(accept.disabled, true);
  await send(click);
  const replies = recorded.posted.slice(before) as Record<string, unknown>[];
  assert.deepEqual(replies.map(message => message.type), ["inbox-action-error", "config-resolve-ended"]);
  for (const reply of replies) deliver(reply);
  assert.deepEqual(replies[1], { type: "config-resolve-ended", requestId: click.requestId });
  assert.equal(doc.querySelector("[data-inbox-error]")!.textContent, "Could not resolve the proposed change.");
  assert.equal(accept.disabled, false);
  assert.equal(resolvePendingConfigEdit.mock.callCount(), 0);
  await send(posted.at(-1));
});

test("a pathless proposal and a row the host no longer holds both show the fallback without resolving", async (t) => {
  const pathless = attentionItem({ deep_link: { kind: "settings" } });
  const stale = twoStagedSettings()[1];
  const items = [pathless, stale];
  const resolvePendingConfigEdit = t.mock.fn(async () => ({ ok: true }));
  let current = items;
  const { doc, panel, posted, deliver } = await mountDashboard(items, {
    ...emptyReads,
    attention: () => readsServing(current).attention(),
    resolvePendingConfigEdit,
  });
  current = [pathless];
  await panel.open();
  assert.deepEqual(lastInboxItems().map(item => item.id), [pathless.id]);
  // The host's new frame is still in transit when the user clicks the old row.
  for (const item of items) {
    const row = doc.querySelector(`.inbox-row[data-id="${item.id}"]`)!;
    const before = recorded.posted.length;
    row.querySelector<HTMLButtonElement>('[data-act="reject"]')!.click();
    const click = posted.at(-1)!;
    await send(click);
    const replies = recorded.posted.slice(before) as Record<string, unknown>[];
    assert.deepEqual(replies.map(message => message.type), ["inbox-action-error", "config-resolve-ended"]);
    assert.deepEqual(replies[1], { type: "config-resolve-ended", requestId: click.requestId });
    for (const reply of replies) deliver(reply);
    assert.equal(row.querySelector("[data-inbox-error]")!.textContent, "Could not resolve the proposed change.");
    await send(posted.at(-1));
  }
  assert.equal(resolvePendingConfigEdit.mock.callCount(), 0);
});

test("a literal setting title preserves markup characters while another proposal typesets math", async () => {
  const literal = attentionItem({
    id: "literal",
    deep_link: { kind: "settings", path: '"integration.uv_path"' },
    title: "Proposed setting change: integration.uv_path → $x$/*/<uv>",
  });
  const math = attentionItem({
    id: "math",
    deep_link: { kind: "settings", path: "research_question" },
    title: "Proposed setting change: research_question → Is $x^2$ invariant?",
  });
  const { doc } = await mountDashboard([literal, math]);
  const literalTitle = doc.querySelector('[data-id="literal"] .summary')!;
  assert.equal(literalTitle.textContent, literal.title);
  assert.equal(literalTitle.childElementCount, 0);
  assert.deepEqual(mathSources(literalTitle), []);
  assert.deepEqual(mathSources(doc.querySelector('[data-id="math"] .summary')!), ["x^2"]);
});

for (const [path, value, title] of [
  ["workflow.auto_flag_clearing", true, "Allow agents to clear flags?"],
  ["workflow.full_auto", true, "Turn on full-auto?"],
  ["workflow", { full_auto: true }, "Turn on full-auto?"],
] as const) {
  test(`Dashboard Accept for ${path} waits for ${title} and reports a confirmed sweep`, async (t) => {
    const item = attentionItem({
      deep_link: { kind: "settings", path },
      title: `Proposed setting change: ${path} → ${value === true ? "on" : JSON.stringify(value)}`,
    });
    const resolvePendingConfigEdit = t.mock.fn(async (_accept: boolean, _token: string, _paths: string[]) => ({
      ok: true, agent_flag_clearing_sweep: { cleared: ["A", "B"] },
    }));
    const { doc, posted, deliver } = await mountDashboard([item], {
      ...readsServing([item]),
      settings: async () => ({ workflow: { auto_flag_clearing: false, full_auto: false } }),
      getPendingConfigEdit: async () => ({ pending_edit: { fields: { [path]: value }, edit_token: "tok-row" } }),
      resolvePendingConfigEdit,
    });
    const accept = doc.querySelector<HTMLButtonElement>('#inbox [data-act="accept"]')!;
    for (const [index, response] of [undefined, "Enable and sweep"].entries()) {
      const question = deferredAnswer<string | undefined>();
      responses.showWarningMessage.push(question.promise);
      accept.click();
      const requestId = posted.at(-1)!.requestId;
      const before = recorded.posted.length;
      const resolving = send(posted.at(-1));
      await new Promise<void>(done => setImmediate(done));
      assert.equal(recorded.showWarningMessage[index][0], title);
      assert.equal(resolvePendingConfigEdit.mock.callCount(), 0);
      assert.equal(postsOfType("config-resolve-ended").length, index);
      assert.equal(accept.disabled, true);
      question.resolve(response);
      await resolving;
      const replies = recorded.posted.slice(before);
      if (!response) assert.deepEqual(replies, [{ type: "config-resolve-ended", requestId }]);
      for (const reply of replies) deliver(reply);
      assert.equal(accept.disabled, false);
      assert.equal(doc.querySelector("[data-inbox-error]")!.textContent, "");
    }
    assert.deepEqual(resolvePendingConfigEdit.mock.calls.map(call => call.arguments), [[true, "tok-row", [path]]]);
    assert.deepEqual(recorded.showInformationMessage, [["Cleared 2 flag(s) from standing review judgments: A, B"]]);
  });
}

test("a thrown resolve refreshes the inbox, shows the row fallback, and logs the failure", async () => {
  const item = attentionItem({});
  const lines: string[] = [];
  const { doc, posted, deliver } = await mountDashboard([item], {
    ...readsServing([item]),
    listProposals: async () => [],
    sessions: async () => [],
    resolvePendingConfigEdit: async () => { throw new Error("transport lost"); },
  }, undefined, { appendLine: line => lines.push(line) });
  const before = recorded.posted.length;
  const reject = doc.querySelector<HTMLButtonElement>('#inbox [data-act="reject"]')!;
  reject.click();
  await send(posted.at(-1));
  const replies = recorded.posted.slice(before) as Record<string, unknown>[];
  assert.deepEqual(replies.map(message => message.type), ["inbox", "inbox-action-error", "config-resolve-ended"]);
  for (const reply of replies) deliver(reply);
  assert.equal(doc.querySelector("[data-inbox-error]")!.textContent, "Could not resolve the proposed change.");
  assert.equal(reject.disabled, false);
  assert.deepEqual(lines, ["OpenPhysics dashboard action failed: transport lost"]);
  assert.deepEqual(recorded.showErrorMessage, []);
  await send(posted.at(-1));
});

test("a resolve whose call and reload both throw shows its row fallback and logs both failures", async () => {
  const item = attentionItem({});
  const lines: string[] = [];
  let resolveFailed = false;
  const client = {
    ...readsServing([item]),
    listProposals: async () => [],
    sessions: async () => [],
    resolvePendingConfigEdit: async () => {
      resolveFailed = true;
      throw new Error("transport lost");
    },
  };
  const { doc, posted, deliver } = await mountDashboard([item], client, undefined, {
    clientProvider: async () => {
      if (resolveFailed) throw new Error("client lookup failed");
      return client as never;
    },
    appendLine: line => lines.push(line),
  });
  const before = recorded.posted.length;
  const reject = doc.querySelector<HTMLButtonElement>('#inbox [data-act="reject"]')!;
  reject.click();
  const click = posted.at(-1)!;
  await send(click);
  const replies = recorded.posted.slice(before) as Record<string, unknown>[];
  assert.deepEqual(replies.map(message => message.type), ["inbox-action-error", "config-resolve-ended"]);
  assert.deepEqual(replies[1], { type: "config-resolve-ended", requestId: click.requestId });
  for (const reply of replies) deliver(reply);
  assert.equal(doc.querySelector("[data-inbox-error]")!.textContent, "Could not resolve the proposed change.");
  assert.equal(reject.disabled, false);
  assert.deepEqual(lines, [
    "OpenPhysics dashboard action failed: transport lost",
    "OpenPhysics dashboard action failed: client lookup failed",
  ]);
  assert.deepEqual(recorded.showErrorMessage, []);
  await send(posted.at(-1));
  assert.deepEqual(recorded.showWarningMessage, []);
});

test("a mounted applied-config row offers the dismiss ✕ and no resolve buttons", async () => {
  const digest = attentionItem({
    id: "config_agent_applied:3",
    tier: 4,
    type: "config_agent_applied",
    title: "An agent changed 3 settings",
    ackable: true,
  });
  const { doc, posted, close } = await mountDashboard([digest]);
  const row = doc.querySelector('.inbox-row[data-id="config_agent_applied:3"]')!;

  assert.equal(row.querySelector('[data-act="accept"]'), null, "nothing is staged to accept");
  assert.equal(row.querySelector('[data-act="reject"]'), null);
  posted.length = 0;
  (row.querySelector('[data-act="dismiss"]') as HTMLButtonElement).click();
  assert.deepEqual(posted, [{ type: "ack-attention", itemId: "config_agent_applied:3" }]);
  close();
});

test("a mounted version-mismatch row hands its Upgrade to the host command", async () => {
  const { doc, posted, close } = await mountDashboard([], undefined, STALE_BACKEND);
  const row = doc.querySelector('.inbox-row[data-id="backend:version-mismatch"]')!;
  assert.ok(row, "the mismatch row rendered");
  assert.equal(row.querySelector('[data-act="dismiss"]'), null, "there is nothing to dismiss");

  posted.length = 0;
  (row.querySelector('[data-act="primary"]') as HTMLButtonElement).click();
  assert.deepEqual(posted, [{ type: "upgrade-backend" }]);
  close();
});

test("a mounted chip copies through the host and takes the confirmation back", async () => {
  const item = attentionItem({
    id: "first_run:1",
    type: "first_run",
    title: "Start here",
    body: 'Run $openphysics-assistant, not <b>"$openphysics-fake"</b>.',
  });
  const { doc, posted, deliver, close } = await mountDashboard([item]);
  const row = doc.querySelector('.inbox-row[data-id="first_run:1"]')!;
  (row.querySelector('[data-act="toggle"]') as HTMLElement).click();

  const chips = [...doc.querySelectorAll("#inbox [data-skill-token]")];
  assert.deepEqual(
    chips.map((c) => c.textContent),
    ["$openphysics-assistant", "$openphysics-fake"],
    "both invocations became chips, punctuation left outside"
  );
  const detail = doc.querySelector(".inbox-detail")!;
  assert.equal(detail.querySelectorAll("b").length, 0, "body markup never became elements");
  assert.match(
    detail.textContent!,
    /, not <b>"\$openphysics-fake"<\/b>\.$/,
    "the escaped text reads back exactly as the body wrote it"
  );

  posted.length = 0;
  (chips[0] as HTMLButtonElement).click();
  assert.deepEqual(posted, [{ type: "copy-skill-token", token: "$openphysics-assistant" }]);

  deliver({ type: "skill-token-copied", token: "$openphysics-assistant" });
  assert.ok(chips[0].classList.contains("copied"), "the chip shows the copy landed");
  assert.ok(!chips[1].classList.contains("copied"), "only the clicked chip does");
  close();
});

test("a mounted row shows a refused resolve by its buttons", async () => {
  const { doc, deliver, close } = await mountDashboard([attentionItem({})]);
  deliver({
    type: "inbox-action-error",
    itemId: "config_pending_edit:1",
    message: "no pending edit is staged",
  });
  const row = doc.querySelector('.inbox-row[data-id="config_pending_edit:1"]')!;
  assert.equal(row.querySelector("[data-inbox-error]")!.textContent, "no pending edit is staged");
  close();
});

// ---- the board, mounted: a card error is rendered, and survives a repaint ----

/** Mount a board carrying one draft card, so the error span can be read off the
 *  DOM the panel's own template built. */
async function mountBoard(over: Partial<TargetRow> = { state: "draft" }) {
  const mounted = await mountDashboard([], readsServingTarget(over));
  mounted.deliver(postsOfType("targets").at(-1));
  return mounted;
}

test("the dashboard shows and links inheritance alongside own flags on cards and in the inbox", async () => {
  const flag = attentionItem({
    id: "flag:DUAL", type: "flag", tier: 3, title: "Dual flag",
    deep_link: { kind: "node", label: "DUAL" },
    meta: { flag_inherited_from: "UPSTREAM" },
  });
  const { doc, posted, deliver, close } = await mountDashboard([flag], {
    ...readsServing([flag]),
    listTargets: async () => [targetRow({ state: "draft", suggested_nodes: ["DUAL", "OLD"] })],
    listNodeLabels: async () => ["DUAL", "OLD", "UPSTREAM"],
    listNodeSummaries: async () => [
      { label: "DUAL", flagged: true, flag_source: "direct", flag_inherited_from: "UPSTREAM" },
      { label: "OLD", flagged: true, flag_source_label: "UPSTREAM" },
      { label: "UPSTREAM", flagged: true, flag_source: "direct", flag_inherited_from: null },
    ],
    listFlaggedNodes: async () => ["DUAL", "OLD", "UPSTREAM"],
  });
  try {
    deliver(postsOfType("targets").at(-1));
    doc.querySelector<HTMLElement>('.target-card[data-id="t1"] [data-act="toggle"]')!.click();
    doc.querySelector<HTMLElement>('.target-card[data-id="t1"] [data-more]')!.click();
    const dual = doc.querySelector('.op-chip [data-node="DUAL"]')!.parentElement!;
    assert.match(dual.textContent!, /⚑ flagged.*⚑ inherited from Upstream/);
    const legacy = doc.querySelector('.op-chip [data-node="OLD"]')!.parentElement!;
    assert.match(legacy.textContent!, /⚑ inherited from Upstream/);
    assert.doesNotMatch(legacy.textContent!, /⚑ flagged/);
    const sources = [
      dual.querySelector<HTMLElement>('[data-node="UPSTREAM"]'),
      legacy.querySelector<HTMLElement>('[data-node="UPSTREAM"]'),
      doc.querySelector<HTMLElement>('.inbox-row[data-id="flag:DUAL"] [data-act="flag-source"]'),
    ];
    for (const source of sources) {
      assert.equal(source?.textContent, "Upstream");
      source!.click();
      assert.deepEqual(posted.at(-1), { type: "open-node", label: "UPSTREAM" });
    }
  } finally {
    close();
  }
});

test("the dashboard keeps newer flag links, warning and total when older node summaries arrive late", async () => {
  const events = new TypedEventRegistry();
  const summaries = (source: string, flagged: boolean) => [
    { label: "DUAL", flagged, flag_source: "direct", flag_inherited_from: source },
    { label: source, flagged: true, flag_source: "direct" },
  ];
  const older = deferredAnswer<ReturnType<typeof summaries>>();
  const newer = deferredAnswer<ReturnType<typeof summaries>>();
  let reads = 0;
  let flaggedReads = 0;
  const mounted = await mountDashboard([], {
    ...readsServingTarget({ state: "draft", suggested_nodes: ["DUAL", "NEW"] }),
    listNodeSummaries: async () => [Promise.resolve(summaries("FIRST", true)), older.promise, newer.promise][reads++],
    listFlaggedNodes: async () => { flaggedReads++; return []; },
  }, undefined, undefined, events);
  try {
    events.dispatch("nodes_changed", { revision: 1 });
    await settle();
    events.dispatch("nodes_changed", { revision: 2 });
    await settle();
    newer.resolve(summaries("NEW", true));
    await settle();
    older.resolve(summaries("OLD", false));
    await settle();
    const card = lastCard("t1")!;
    assert.deepEqual(card.suggestedNodeFlags, {
      DUAL: { flagSource: "direct", flagInheritedFrom: "NEW" },
      NEW: { flagSource: "direct", flagInheritedFrom: null },
    });
    assert.deepEqual(card.flaggedSuggested, ["DUAL", "NEW"]);
    assert.equal(postsOfType("pulse").at(-1)?.flaggedCount, 2);
    assert.equal(flaggedReads, 0);
  } finally { mounted.close(); }
});

/** Every error span the card renders. A collapsed draft carries the one beside
 *  its "Mark ready" button; expanding it adds the detail body's, and both are
 *  built from the same state so they never disagree. */
function cardErrorTexts(doc: Document, id: string): string[] {
  const card = doc.querySelector(`.target-card[data-id="${id}"]`);
  assert.ok(card, `the board mounted a card for ${id}`);
  return [...card.querySelectorAll("[data-target-error]")].map((el) => el.textContent ?? "");
}

/** The same board, with `error` set on every card — what the host posts once a
 *  write has been refused. */
function boardCarrying(error: string): Record<string, unknown> {
  const board = postsOfType("targets").at(-1)! as Record<string, unknown>;
  return {
    ...board,
    cards: (board.cards as Array<Record<string, unknown>>).map((c) => ({ ...c, error })),
  };
}

test("a card model carrying an error renders it into every error span the card has", async () => {
  const { doc, deliver, close } = await mountBoard();
  assert.deepEqual(cardErrorTexts(doc, "t1"), [""], "a clean card says nothing");

  deliver(boardCarrying("target 't1' has no deliverables"));
  assert.deepEqual(
    cardErrorTexts(doc, "t1"),
    ["target 't1' has no deliverables"],
    "the collapsed row's span carries it without the card being opened"
  );

  // Opening the card adds the detail body's span; it is built from the same
  // state, so it comes up already carrying the error rather than blank.
  (doc.querySelector('.target-card[data-id="t1"] [data-act="toggle"]') as HTMLElement).click();
  assert.deepEqual(
    cardErrorTexts(doc, "t1"),
    ["target 't1' has no deliverables", "target 't1' has no deliverables"],
    "both spans agree, so the message shows whichever is visible"
  );
  close();
});

test("a repaint of the same board reproduces the error instead of wiping it", async () => {
  const { doc, deliver, close } = await mountBoard();
  const withError = boardCarrying("target is queued; unset active from the queue instead");
  deliver(withError);
  assert.match(cardErrorTexts(doc, "t1")[0], /queued/);

  // The repaint that used to arrive after the message and blank the span. It
  // now rebuilds the card from the same state, so it repaints the error too.
  deliver(withError);
  assert.match(
    cardErrorTexts(doc, "t1")[0],
    /queued/,
    "the span is rebuilt from the model, so a repaint cannot lose it"
  );
  close();
});

/** A blocked card holding a staged edit, as the engine serves one. */
function stagedEdit(deliverable: string, editToken?: string): Partial<TargetRow> {
  return {
    state: "blocked",
    pending_edit: {
      fields: { deliverables: [deliverable] },
      proposed_at: "2026-12-04T00:00:00Z",
      actor: "agent",
      ...(editToken !== undefined ? { edit_token: editToken } : {}),
    },
  };
}

test("a board that arrives while a field has focus, then a click, sends the token that was drawn", async () => {
  const { doc, posted, deliver, close } = await mountBoard(stagedEdit("shown", "tok-shown"));
  (doc.querySelector('.target-card[data-id="t1"] [data-act="toggle"]') as HTMLElement).click();
  const field = doc.querySelector<HTMLTextAreaElement>('[data-sf-id="target:t1:label"] .op-sf-input');
  assert.ok(field, "the card's label field is mounted");
  field.focus();

  // An agent stages again; the board the host posts is held back behind the
  // field that has focus, so the page still shows the earlier edit.
  const board = postsOfType("targets").at(-1)! as Record<string, unknown>;
  deliver({
    ...board,
    cards: (board.cards as Array<Record<string, unknown>>).map((c) => ({
      ...c,
      pendingEdit: { fields: { deliverables: ["staged again"] }, proposedAt: null, editToken: "tok-later" },
    })),
  });
  const block = doc.querySelector('.target-card[data-id="t1"] .pending-edit')!;
  assert.match(block.textContent ?? "", /shown/);

  posted.length = 0;
  (block.querySelector('[data-pending="accept"]') as HTMLButtonElement).click();
  assert.deepEqual(
    posted.filter((m) => m.type === "target-pending-edit"),
    [{ type: "target-pending-edit", targetId: "t1", accept: true, editToken: "tok-shown" }],
  );
  close();
});

test("a staged edit drawn with no token sends none", async () => {
  const { doc, posted, close } = await mountBoard(stagedEdit("shown"));
  (doc.querySelector('.target-card[data-id="t1"] [data-act="toggle"]') as HTMLElement).click();
  posted.length = 0;
  (doc.querySelector('.target-card[data-id="t1"] [data-pending="reject"]') as HTMLButtonElement).click();
  assert.deepEqual(
    posted.filter((m) => m.type === "target-pending-edit"),
    [{ type: "target-pending-edit", targetId: "t1", accept: false, editToken: null }],
  );
  close();
});

test("a paste with no known labels shows the webview's own refusal at the card", async () => {
  const { doc, dom, close } = await mountBoard();
  const card = doc.querySelector('.target-card[data-id="t1"]')!;
  const event = new dom.window.Event("paste", { bubbles: true, cancelable: true });
  // The clipboard the paste handler reads; none of these are graph-node labels.
  (event as unknown as Record<string, unknown>).clipboardData = {
    getData: () => "not_a_node other_nonsense",
  };
  card.dispatchEvent(event);

  assert.match(
    cardErrorTexts(doc, "t1")[0],
    /no graph-node labels in the clipboard/,
    "the host never sees this paste, so the webview raises it locally"
  );
  close();
});

test("a board the host posts afterwards settles the webview's local refusal", async () => {
  const { doc, dom, deliver, close } = await mountBoard();
  const card = doc.querySelector('.target-card[data-id="t1"]')!;
  const event = new dom.window.Event("paste", { bubbles: true, cancelable: true });
  (event as unknown as Record<string, unknown>).clipboardData = {
    getData: () => "not_a_node",
  };
  card.dispatchEvent(event);
  assert.match(cardErrorTexts(doc, "t1")[0], /no graph-node labels/);

  // The host's next word on this card is the one that stands.
  deliver(postsOfType("targets").at(-1));
  assert.deepEqual(
    cardErrorTexts(doc, "t1"),
    [""],
    "the local overlay lives only until the host answers for the card"
  );
  close();
});

// ---- resume, mounted: the button is a blocked-state affordance --------------

/** The card's lifecycle buttons, by their `data-act` / `data-transition` verb. */
function lifecycleVerbs(doc: Document, id: string): string[] {
  const card = doc.querySelector(`.target-card[data-id="${id}"]`);
  assert.ok(card, `the board mounted a card for ${id}`);
  return [...card.querySelectorAll(".actions button")].map(
    (el) => el.getAttribute("data-act") ?? `→${el.getAttribute("data-transition")}`,
  );
}

test("a blocked card offers Resume and keeps the other exits, with no Reopen", async () => {
  const { doc, close } = await mountBoard({ state: "blocked" });
  (doc.querySelector('.target-card[data-id="t1"] [data-act="toggle"]') as HTMLElement).click();

  assert.deepEqual(lifecycleVerbs(doc, "t1"), [
    "why",
    "resume",
    "accept-blocked",
    "complete",
    "delete",
  ]);
  close();
});

test("a completed card offers Resume, and no card offers a reopen", async () => {
  const { doc, close } = await mountBoard({ state: "completed" });
  doc.querySelector<HTMLElement>("#doneHead")?.click();
  (doc.querySelector('.target-card[data-id="t1"] [data-act="toggle"]') as HTMLElement).click();

  const verbs = lifecycleVerbs(doc, "t1");
  assert.ok(verbs.includes("resume"), "a completed target continues through Resume");
  // `blocked → ready` and `completed → ready` are no longer requestable, so the
  // board must not offer a button that can only fail.
  assert.equal(verbs.includes("→ready"), false);
  close();
});

test("Resume is offered on the settled states and on nothing else", async () => {
  const states: TargetRow["state"][] = ["draft", "ready", "queued", "inflight"];
  for (const state of states) {
    const { doc, close } = await mountBoard({ state });
    try {
      (doc.querySelector('.target-card[data-id="t1"] [data-act="toggle"]') as HTMLElement).click();
      assert.equal(
        lifecycleVerbs(doc, "t1").includes("resume"),
        false,
        `a ${state} target has nothing to resume`
      );
    } finally {
      close();
    }
  }
});

test("the mounted Resume button hands the target to the host's confirm flow", async () => {
  const { doc, posted, close } = await mountBoard({ state: "blocked" });
  (doc.querySelector('.target-card[data-id="t1"] [data-act="toggle"]') as HTMLElement).click();

  posted.length = 0;
  (doc.querySelector('.target-card[data-id="t1"] [data-act="resume"]') as HTMLButtonElement).click();
  assert.deepEqual(posted, [
    { type: "target-resume", targetId: "t1", label: "Blocked target" },
  ]);
  close();
});

test("the Resume button's copy names what it keeps", async () => {
  const { doc, close } = await mountBoard({ state: "blocked" });
  (doc.querySelector('.target-card[data-id="t1"] [data-act="toggle"]') as HTMLElement).click();
  const card = doc.querySelector('.target-card[data-id="t1"]')!;

  const resume = card.querySelector('[data-act="resume"]')!;
  assert.equal(resume.textContent, "Resume…");
  assert.match(resume.getAttribute("title")!, /same plan, same revision/);
  close();
});

test("the completed card's Resume copy names the review pass it serves", async () => {
  const { doc, close } = await mountBoard({ state: "completed" });
  doc.querySelector<HTMLElement>("#doneHead")?.click();
  (doc.querySelector('.target-card[data-id="t1"] [data-act="toggle"]') as HTMLElement).click();
  const card = doc.querySelector('.target-card[data-id="t1"]')!;

  const resume = card.querySelector('[data-act="resume"]')!;
  assert.equal(resume.textContent, "Resume…");
  assert.match(resume.getAttribute("title")!, /same revision/);
  assert.match(resume.getAttribute("title")!, /approvals, briefs, and reports stay linked/);
  close();
});

// ---- node-edit proposals: one inbox card each -------------------------------

function nodeProposal(over: Partial<NodeEditProposal> = {}): NodeEditProposal {
  return {
    id: 11,
    subject_kind: "node",
    subject: "HORIZON_AREA",
    subject_label_snapshot: "HORIZON_AREA",
    proposer: "Curator",
    rationale: "The area formula drops the factor of 4.\nSecond line, not shown.",
    created_at: "2026-08-31T10:00:00Z",
    stale: false,
    proposed: { content: "new" },
    current: { content: "old" },
    ...over,
  };
}

/** The reads with a fixed proposal queue, so its inbox cards can be asserted. */
function readsServingProposals(proposals: NodeEditProposal[]) {
  return { ...emptyReads, listProposals: async () => proposals };
}

test("a pending proposal joins the inbox as one card carrying subject and rationale", async () => {
  await openWith(readsServingProposals([nodeProposal()]));
  const items = lastInboxItems();
  assert.equal(items.length, 1);
  const [card] = items;
  assert.equal(card.id, "node_proposal:11");
  assert.equal(card.tier, 2, "a proposal needs review, not repair");
  assert.equal(
    card.title,
    "HORIZON_AREA — The area formula drops the factor of 4.",
    "the card carries the subject and one line of rationale"
  );
  assert.equal(card.body, "Proposed by Curator · 2026-08-31T10:00:00Z");
  assert.equal(card.inlineResolve, false, "the verbs live on the diff panel");
  assert.equal(card.ackable, false);
  assert.deepEqual(card.link, { kind: "proposal", proposalId: 11 });
});

test("one card per pending proposal", async () => {
  await openWith(
    readsServingProposals([nodeProposal(), nodeProposal({ id: 12, subject_kind: "prenode" })])
  );
  assert.deepEqual(
    lastInboxItems().map((item) => item.id),
    ["node_proposal:11", "node_proposal:12"]
  );
});

test("a proposal with no rationale falls back to the subject alone", async () => {
  await openWith(readsServingProposals([nodeProposal({ rationale: "" })]));
  assert.equal(lastInboxItems()[0].title, "HORIZON_AREA");
});

test("proposal cards sit alongside the attention items rather than replacing them", async () => {
  const client = {
    ...readsServing([attentionItem({})]),
    listProposals: async () => [nodeProposal()],
  };
  await openWith(client);
  assert.deepEqual(
    lastInboxItems().map((item) => item.id),
    ["config_pending_edit:1", "node_proposal:11"]
  );
});

test("a mounted proposal card opens the diff panel for its own proposal", async () => {
  const { doc, posted, close } = await mountDashboard([], readsServingProposals([nodeProposal()]));
  const row = doc.querySelector('.inbox-row[data-id="node_proposal:11"]')!;
  assert.ok(row, "the proposal row rendered");
  assert.equal(row.querySelector('[data-act="accept"]'), null, "nothing is settled from here");

  posted.length = 0;
  (row.querySelector('[data-act="primary"]') as HTMLButtonElement).click();
  assert.deepEqual(posted, [{ type: "open-proposal", proposalId: 11 }]);
  close();
});

test("the dashboard proposal shortcut carries both marks and links its inherited source", async () => {
  const { doc, posted, close } = await mountDashboard([], readsServingProposals([
    nodeProposal({ subject_flag: "direct", subject_flag_inherited_from: "TIP" }),
    nodeProposal({ id: 12, subject_flag: "inherited" }),
  ]));
  try {
    const dual = doc.querySelector('.inbox-row[data-id="node_proposal:11"]')!;
    assert.match(dual.textContent!, /⚑ flagged.*Inherited from Tip/);
    dual.querySelector<HTMLButtonElement>('[data-act="flag-source"]')!.click();
    assert.deepEqual(posted.at(-1), { type: "open-node", label: "TIP" });
    assert.match(doc.querySelector('.inbox-row[data-id="node_proposal:12"]')!.textContent!, /⚑ inherited/);
  } finally { close(); }
});

test("expanding a mounted proposal card reveals the proposer and the timestamp", async () => {
  const { doc, close } = await mountDashboard([], readsServingProposals([nodeProposal()]));
  const row = doc.querySelector('.inbox-row[data-id="node_proposal:11"]')!;
  (row.querySelector('[data-act="toggle"]') as HTMLElement).click();

  assert.equal(
    doc.querySelector(".inbox-detail")!.textContent,
    "Proposed by Curator · 2026-08-31T10:00:00Z"
  );
  close();
});

test("the open-proposal message reaches the review command with the card's id", async () => {
  await openWith(readsServingProposals([nodeProposal()]));
  recorded.executeCommand.length = 0;
  await send({ type: "open-proposal", proposalId: 11 });

  assert.deepEqual(recorded.executeCommand, [["openphysics.openProposalReview", 11]]);
});

// ---- mounted rows render TeX ----------------------------------------------------

test("an inbox row renders its title and body, with the skill chips between them", async () => {
  const item = attentionItem({
    id: "first_run:1",
    type: "first_run",
    title: "Start with $E = mc^2$",
    body: "Run $openphysics-assistant against $\\Lambda$.",
  });
  const { doc, close } = await mountDashboard([item]);
  try {
    const row = doc.querySelector('.inbox-row[data-id="first_run:1"]')!;
    assert.deepEqual(mathSources(row), ["E = mc^2"], "the title renders");
    (row.querySelector('[data-act="toggle"]') as HTMLElement).click();

    const detail = doc.querySelector(".inbox-detail")!;
    assert.deepEqual(mathSources(detail), ["\\Lambda"], "the body's math renders");
    assert.deepEqual(
      [...detail.querySelectorAll("[data-skill-token]")].map((c) => c.textContent),
      ["$openphysics-assistant"],
      "and the invocation is still a chip, not math",
    );
  } finally {
    close();
  }
});

test("markup in an inbox title or body stays literal", async () => {
  const item = attentionItem({
    id: "flag:1",
    type: "flag",
    title: "<b>not bold</b>",
    body: "<i>also plain</i>",
  });
  const { doc, close } = await mountDashboard([item]);
  try {
    const row = doc.querySelector('.inbox-row[data-id="flag:1"]')!;
    const summary = row.querySelector("[data-tex-title]")!;
    assert.equal(summary.querySelector("b"), null);
    assert.equal(summary.textContent, "<b>not bold</b>");
    (row.querySelector('[data-act="toggle"]') as HTMLElement).click();
    const detail = doc.querySelector(".inbox-detail")!;
    assert.equal(detail.querySelector("i"), null);
    assert.equal(detail.textContent, "<i>also plain</i>");
  } finally {
    close();
  }
});

test("a pulse row renders its text, and markup in it stays literal", async () => {
  const client = {
    ...emptyReads,
    changes: async () => ({
      changes: [
        {
          change_id: 1,
          node_id: 1,
          session_id: "s",
          turn_id: null,
          node_label_snapshot: "a-node",
          target_kind: "node",
          target_id: null,
          target_label_snapshot: null,
          operation: "flag",
          actor: "agent",
          field: null,
          old_value: null,
          new_value: "the $g_{\\mu\\nu}$ sign is wrong, <b>not bold</b>",
          reason: null,
          created_at: "2026-08-04T09:00:00Z",
          attribution_status: "certain",
        },
      ],
    }),
  };
  const { doc, deliver, close } = await mountDashboard([], client);
  try {
    deliver(postsOfType("pulse").at(-1));
    const row = doc.querySelector("#pulse .pulse-row")!;
    assert.deepEqual(mathSources(row), ["g_{\\mu\\nu}"]);
    const text = row.querySelector("[data-tex-text]")!;
    assert.equal(text.querySelector("b"), null);
    assert.match(text.textContent!, /<b>not bold<\/b>/);
  } finally {
    close();
  }
});

test("a target card's staged value renders, and markup in one stays literal", async () => {
  const client = readsServingTarget({
    state: "ready",
    pending_edit: {
      fields: { deliverables: ["a bound on $\\epsilon$", "<b>not bold</b>"] },
      proposed_at: null,
    },
  } as never);
  const { doc, deliver, close } = await mountDashboard([], client);
  try {
    deliver(postsOfType("targets").at(-1));
    // The staging block lives in the card detail, which only an expanded card has.
    (doc.querySelector('.target-card[data-id="t1"] [data-act="toggle"]') as HTMLElement).click();
    const block = doc.querySelector(".pending-edit")!;
    assert.deepEqual(mathSources(block), ["\\epsilon"]);
    const value = block.querySelector("[data-tex-pending]")!;
    assert.equal(value.querySelector("b"), null);
    assert.match(value.textContent!, /<b>not bold<\/b>/);
  } finally {
    close();
  }
});

// ---- the keyed-list mount contract, at the panel ---------------------------------

/** Let the panel's fire-and-forget SSE reloads settle. */
function settle(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

test("an unchanged inbox row is not re-typeset while a changed one is", async () => {
  let served: AttentionItem[] = [
    attentionItem({ id: "flag:A", type: "flag", title: "Stable $x^2$ title" }),
    attentionItem({ id: "flag:B", type: "flag", title: "Will change $y^2$" }),
  ];
  const events = new TypedEventRegistry();
  const { doc, deliver, close } = await mountDashboard(
    [],
    {
      ...emptyReads,
      attention: async () => ({
        items: served,
        counts_by_tier: {},
        total: served.length,
        top_tier: served.length ? served[0].tier : null,
        generated_at: "",
      }),
    },
    undefined,
    undefined,
    events,
  );
  try {
    const rowA = doc.querySelector('.inbox-row[data-id="flag:A"]')!;
    const rowB = doc.querySelector('.inbox-row[data-id="flag:B"]')!;
    assert.deepEqual(mathSources(rowA), ["x^2"]);
    assert.deepEqual(mathSources(rowB), ["y^2"]);
    const mathA = mathNodes(rowA)[0];
    const mathB = mathNodes(rowB)[0];

    // A second attention tick: A is identical, B's title moved.
    served = [
      attentionItem({ id: "flag:A", type: "flag", title: "Stable $x^2$ title" }),
      attentionItem({ id: "flag:B", type: "flag", title: "Changed $z^2$" }),
    ];
    events.dispatch("attention_changed", { revision: 2 });
    await settle();
    deliver(postsOfType("inbox").at(-1));

    // A was untouched: same row node, same math node — onMount never re-fired.
    assert.equal(doc.querySelector('.inbox-row[data-id="flag:A"]'), rowA);
    assert.equal(mathNodes(rowA)[0], mathA, "the unchanged row keeps its math node");
    // B was refilled, so it was re-typeset into a fresh node carrying the new TeX.
    const rowBAfter = doc.querySelector('.inbox-row[data-id="flag:B"]')!;
    assert.deepEqual(mathSources(rowBAfter), ["z^2"]);
    assert.notEqual(mathNodes(rowBAfter)[0], mathB, "the changed row is typeset afresh");
  } finally {
    close();
  }
});

test("an unchanged pulse row is not re-typeset while a changed one is", async () => {
  const changeRow = (id: number, newValue: string) => ({
    change_id: id,
    node_id: id,
    session_id: "s",
    turn_id: null,
    node_label_snapshot: `node-${id}`,
    target_kind: "node",
    target_id: null,
    target_label_snapshot: null,
    operation: "flag",
    actor: "agent",
    field: null,
    old_value: null,
    new_value: newValue,
    reason: null,
    created_at: "2026-08-04T09:00:00Z",
    attribution_status: "certain",
  });
  let served = [changeRow(1, "stable $x^2$"), changeRow(2, "will change $y^2$")];
  const events = new TypedEventRegistry();
  const { doc, deliver, close } = await mountDashboard(
    [],
    { ...emptyReads, changes: async () => ({ changes: served }) },
    undefined,
    undefined,
    events,
  );
  try {
    deliver(postsOfType("pulse").at(-1));
    const rowA = doc.querySelector('#pulse [data-key="c1"]')!;
    const rowB = doc.querySelector('#pulse [data-key="c2"]')!;
    assert.deepEqual(mathSources(rowA), ["x^2"]);
    assert.deepEqual(mathSources(rowB), ["y^2"]);
    const mathA = mathNodes(rowA)[0];
    const mathB = mathNodes(rowB)[0];

    served = [changeRow(1, "stable $x^2$"), changeRow(2, "changed $z^2$")];
    events.dispatch("changes_changed", { revision: 2 });
    await settle();
    deliver(postsOfType("pulse").at(-1));

    assert.equal(doc.querySelector('#pulse [data-key="c1"]'), rowA);
    assert.equal(mathNodes(rowA)[0], mathA, "the unchanged row keeps its math node");
    const rowBAfter = doc.querySelector('#pulse [data-key="c2"]')!;
    assert.deepEqual(mathSources(rowBAfter), ["z^2"]);
    assert.notEqual(mathNodes(rowBAfter)[0], mathB, "the changed row is typeset afresh");
  } finally {
    close();
  }
});

// ---- inbox: the checkpoint arrival item --------------------------------------------

function arrivalItem(): AttentionItem {
  const origin = "origin-3f9c1a7b04e2d856";
  return attentionItem({
    id: `sharing_arrival:${origin}:${"a".repeat(64)},${"b".repeat(64)}`,
    tier: 4,
    type: "sharing_arrival",
    title: "Ada has created 2 new checkpoints in Group calculations",
    deep_link: { kind: "sharing", origin_id: origin },
    created_at: "2026-09-27T10:40:00Z",
    ackable: true,
    meta: {
      origin_id: origin,
      collaborator_name: "Ada",
      checkpoints: [
        { checkpoint_id: "a".repeat(64), created_at: "2026-09-27T10:30:00Z" },
        { checkpoint_id: "b".repeat(64), created_at: "2026-09-27T10:40:00Z" },
      ],
    },
  });
}

test("an arrival item's link carries its origin and the checkpoints it lists", async () => {
  await openWith(readsServing([arrivalItem()]));
  const [item] = lastInboxItems();
  assert.deepEqual(item.link, {
    kind: "sharing",
    label: undefined,
    targetId: undefined,
    entryId: undefined,
    checkId: undefined,
    path: undefined,
    originId: "origin-3f9c1a7b04e2d856",
    checkpoints: ["a".repeat(64), "b".repeat(64)],
  });
  assert.equal(item.ackable, true, "the ✕ dismisses exactly the checkpoints it lists");
});

test("a mounted arrival item opens the sharing panel on its origin", async () => {
  const item = arrivalItem();
  const { doc, posted, close } = await mountDashboard([item]);
  const row = [...doc.querySelectorAll(".inbox-row")].find(
    (node) => node.getAttribute("data-id") === item.id
  )!;
  assert.ok(row, "the arrival row rendered");
  posted.length = 0;
  (row.querySelector('[data-act="primary"]') as HTMLButtonElement).click();
  assert.equal(posted.length, 1);
  const [message] = JSON.parse(JSON.stringify(posted));
  assert.deepEqual(message, {
    type: "open-sharing",
    originId: "origin-3f9c1a7b04e2d856",
    checkpoints: ["a".repeat(64), "b".repeat(64)],
  });

  await send(message);
  assert.deepEqual(recorded.executeCommand.at(-1), [
    "openphysics.openSharing",
    { originId: "origin-3f9c1a7b04e2d856", checkpoints: ["a".repeat(64), "b".repeat(64)] },
  ]);
  close();
});

test("the strip's sharing entry opens the sharing panel where it stands", async () => {
  const { doc, posted, close } = await mountDashboard([]);
  posted.length = 0;
  (doc.getElementById("sharingBtn") as HTMLButtonElement).click();
  assert.deepEqual(posted, [{ type: "open-sharing" }]);
  await send(posted[0]);
  assert.deepEqual(recorded.executeCommand.at(-1), ["openphysics.openSharing"]);
  close();
});

// ---- pulse: judgments, mounted -----------------------------------------------------

function judgedItem(over: Partial<JudgmentRunItem>): JudgmentRunItem {
  return {
    kind: "node",
    label: "A",
    ref: "A",
    verdict: "NOISSUE",
    effect: "verified",
    cleared_flag: false,
    ...over,
  };
}

function judgmentEntry(
  id: number,
  items: JudgmentRunItem[],
  over: Partial<ChangeRow> = {},
): ChangeRow {
  return {
    change_id: id,
    node_id: null,
    session_id: "sess-r",
    turn_id: null,
    node_label_snapshot: null,
    target_kind: "node",
    target_id: null,
    target_label_snapshot: null,
    operation: "judgment_run",
    actor: "agent",
    field: null,
    old_value: null,
    new_value: null,
    reason: null,
    created_at: "2026-11-30T12:00:00Z",
    attribution_status: "certain",
    run_session: "sess-r",
    run_items: items,
    run_verified_downstream: 0,
    ...over,
  };
}

/** A lone judgment's entry: its row's subject fields kept, no session. */
function loneEntry(id: number, item: JudgmentRunItem): ChangeRow {
  return judgmentEntry(id, [item], {
    run_session: null,
    session_id: null,
    node_label_snapshot: item.label,
    target_label_snapshot: item.label,
    target_id: "9",
    node_id: 9,
  });
}

/** Mount the dashboard over a served change list `serve()` answers at each
 *  fetch, with a real memento for the saved type filter and a board holding
 *  the target `t1`. Scrolls are recorded by the card's id. */
async function mountPulse(serve: () => ChangeRow[], events?: TypedEventRegistry) {
  resetVscodeMock();
  const deps = makeDeps(false, {
    ...emptyReads,
    listTargets: async () => [targetRow({ id: "t1", label: "T", state: "ready" })],
    changes: async () => ({ changes: serve() }),
  });
  deps.context = { ...deps.context, globalState: makeMemento() } as unknown as vscode.ExtensionContext;
  const panel = new DashboardPanel(deps, events ?? registry);
  await panel.open();
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  const html = String(recorded.webviewPanels.at(-1)!.webview.html);
  const dom = new JSDOM(html, { runScripts: "outside-only" });
  mountedWindows.push(dom.window);
  const posted: Array<Record<string, unknown>> = [];
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: (m: unknown) => posted.push({ ...(m as Record<string, unknown>) }),
    getState: () => undefined,
    setState: () => undefined,
  });
  const scrolled: string[] = [];
  (dom.window as unknown as { HTMLElement: { prototype: Record<string, unknown> } }).HTMLElement.prototype
    .scrollIntoView = function (this: Element) {
      scrolled.push(this.getAttribute("data-id") ?? "?");
    };
  installSmartFieldRuntime(dom);
  installKatexStub(dom);
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent && script.textContent.trim()) {
      dom.window.eval(script.textContent);
    }
  }
  const deliver = (data: unknown): void => {
    dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data }));
  };
  deliver(postsOfType("targets").at(-1));
  deliver(postsOfType("pulse").at(-1));
  return { panel, doc: dom.window.document, posted, scrolled, deliver, close: () => dom.window.close() };
}

/** The feed's rows, less those fading out of it. */
function pulseRows(doc: Document): Element[] {
  return [...doc.querySelectorAll('#pulse > [data-key]:not([data-leaving="1"]) .pulse-row')];
}

function judgedLines(doc: Document): string[] {
  return [...doc.querySelectorAll("#pulse .judged-items .judged-item")].map((el) => el.textContent ?? "");
}

const CRITIC_ITEMS = [
  judgedItem({}),
  judgedItem({ kind: "prenode", label: "draft:h", ref: "draft:h", verdict: "SERIOUS", effect: "recorded" }),
  judgedItem({ kind: "target_completion", label: "T", ref: "t1", verdict: "WARNING", effect: "recorded" }),
  judgedItem({ kind: "file", label: "write-up/section-3.md", ref: null, effect: "recorded" }),
];

test("a dispatch's judgments are one line that expands to one line an item", async () => {
  const { doc, posted, scrolled, close } = await mountPulse(() => [judgmentEntry(7, CRITIC_ITEMS)]);
  try {
    const rows = pulseRows(doc);
    assert.equal(rows.length, 1);
    const row = rows[0];
    assert.equal(row.querySelector("[data-link]"), null, "the run links nothing of its own");
    assert.equal(
      row.querySelector("[data-tex-text]")!.textContent,
      "judged 4 items: 1 node, 1 draft, 1 file, 1 target completion — 2 NOISSUE, 1 WARNING, 1 SERIOUS"
    );
    const toggle = row.querySelector("[data-cascade-toggle]") as HTMLElement;
    assert.equal(toggle.getAttribute("title"), "Show what was judged");
    assert.deepEqual(judgedLines(doc), [], "closed until expanded");

    toggle.click();
    assert.deepEqual(judgedLines(doc), [
      "«A» — NOISSUE, verified",
      "«draft:h» — SERIOUS",
      "target completion «T» — WARNING",
      "«write-up/section-3.md» — NOISSUE",
    ]);
    const lines = [...doc.querySelectorAll("#pulse .judged-item")];
    posted.length = 0;
    (lines[0].querySelector("[data-judged-node]") as HTMLElement).click();
    (lines[1].querySelector("[data-judged-node]") as HTMLElement).click();
    assert.deepEqual(posted, [
      { type: "open-node", label: "A" },
      { type: "open-node", label: "draft:h" },
    ]);
    const targetLink = lines[2].querySelector("[data-judged-target]") as HTMLElement;
    assert.equal(targetLink.getAttribute("data-judged-target"), "t1");
    targetLink.click();
    assert.ok(scrolled.includes("t1"), "the target's card is brought into view by its id");
    assert.equal(lines[3].querySelector("button"), null, "a file's path is plain text");
  } finally {
    close();
  }
});

test("a judged item's label is shown as stored, markup in it as text", async () => {
  const { doc, close } = await mountPulse(() => [
    judgmentEntry(7, [judgedItem({ label: "<b>not bold</b>", ref: "<b>not bold</b>" })]),
  ]);
  try {
    (pulseRows(doc)[0].querySelector("[data-cascade-toggle]") as HTMLElement).click();
    const line = doc.querySelector("#pulse .judged-item")!;
    assert.equal(line.querySelector("b"), null);
    assert.equal(line.textContent, "«<b>not bold</b>» — NOISSUE, verified");
  } finally {
    close();
  }
});

test("a judged item's link carries the label and the target id whole, a quote and an ampersand in them", async () => {
  const node = 'A "B" &amp; C';
  const target = 't"1&amp;';
  const { doc, posted, close } = await mountPulse(() => [
    judgmentEntry(7, [
      judgedItem({ label: node, ref: node }),
      judgedItem({ kind: "target_completion", label: "T", ref: target, effect: "recorded" }),
    ]),
  ]);
  try {
    (pulseRows(doc)[0].querySelector("[data-cascade-toggle]") as HTMLElement).click();
    const nodeLink = doc.querySelector("#pulse [data-judged-node]") as HTMLElement;
    assert.equal(nodeLink.getAttribute("data-judged-node"), node);
    posted.length = 0;
    nodeLink.click();
    assert.deepEqual(posted, [{ type: "open-node", label: node }]);
    const targetLink = doc.querySelector("#pulse [data-judged-target]") as HTMLElement;
    assert.equal(targetLink.getAttribute("data-judged-target"), target);
  } finally {
    close();
  }
});

test("a run that gains an item keeps its row and stays open", async () => {
  let served = [judgmentEntry(7, [judgedItem({}), judgedItem({ label: "B", ref: "B" })])];
  const events = new TypedEventRegistry();
  const { doc, deliver, close } = await mountPulse(() => served, events);
  try {
    const wrapper = doc.querySelector('#pulse [data-key="c7"]')!;
    assert.ok(wrapper);
    (wrapper.querySelector("[data-cascade-toggle]") as HTMLElement).click();
    assert.equal(judgedLines(doc).length, 2);

    served = [
      judgmentEntry(7, [judgedItem({}), judgedItem({ label: "B", ref: "B" }), judgedItem({ label: "C", ref: "C" })]),
    ];
    events.dispatch("changes_changed", { revision: 2 });
    await settle();
    deliver(postsOfType("pulse").at(-1));

    assert.equal(doc.querySelector('#pulse [data-key="c7"]'), wrapper, "the same keyed row");
    assert.deepEqual(judgedLines(doc), [
      "«A» — NOISSUE, verified",
      "«B» — NOISSUE, verified",
      "«C» — NOISSUE, verified",
    ]);
  } finally {
    close();
  }
});

test("a judgment no dispatch wrote is an ordinary line, its link its item's", async () => {
  const { doc, posted, close } = await mountPulse(() => [
    loneEntry(8, judgedItem({ kind: "file", label: "write-up/section-3.md", ref: null, effect: "recorded" })),
    loneEntry(7, judgedItem({ verdict: "WARNING", effect: "flagged" })),
  ]);
  try {
    const [file, node] = pulseRows(doc);
    assert.equal(node.querySelector("[data-tex-text]")!.textContent, "judged «A»: WARNING (flagged)");
    assert.equal(node.querySelector("[data-cascade-toggle]"), null);
    posted.length = 0;
    (node.querySelector("[data-link]") as HTMLElement).click();
    assert.deepEqual(posted, [{ type: "open-node", label: "A" }]);
    assert.equal(
      file.querySelector("[data-tex-text]")!.textContent,
      "judged file «write-up/section-3.md»: NOISSUE"
    );
    assert.equal(file.querySelector("[data-link]"), null, "a file's line opens nothing");
    assert.equal(file.querySelector("[data-cascade-toggle]"), null);
  } finally {
    close();
  }
});

test("a run's line and a lone line each hide the judgments' type, and the filter shows both again", async () => {
  const { doc, posted, deliver, close } = await mountPulse(() => [
    judgmentEntry(9, [judgedItem({})]),
    loneEntry(8, judgedItem({ label: "B", ref: "B" })),
    {
      ...judgmentEntry(7, []),
      operation: "create",
      run_session: undefined,
      run_items: undefined,
      node_label_snapshot: "C",
    },
  ]);
  const visible = () =>
    pulseRows(doc).map((row) => row.getAttribute("data-typekey"));
  try {
    assert.deepEqual(visible(), ["judgments:judge", "judgments:judge", "nodes:create"]);
    for (const index of [0, 1]) {
      posted.length = 0;
      (pulseRows(doc)[index].querySelector("[data-hide]") as HTMLElement).click();
      assert.deepEqual(posted, [{ type: "toggle-pulse-type", key: "judgments:judge", enabled: false }]);
      await send(posted[0]);
      deliver(postsOfType("pulse").at(-1));
      assert.deepEqual(visible(), ["nodes:create"], "both judgment lines are hidden");
      await send({ type: "toggle-pulse-type", key: "judgments:judge", enabled: true });
      deliver(postsOfType("pulse").at(-1));
      assert.deepEqual(visible(), ["judgments:judge", "judgments:judge", "nodes:create"]);
    }
  } finally {
    close();
  }
});

// ---- the incomplete-report mark, mounted ---------------------------------------

/** The card's state pill: its classes, its text and its hover. */
function statePill(doc: Document, id: string): { classes: string[]; text: string; title: string } {
  const pill = doc.querySelector(`.target-card[data-id="${id}"] .collapsed-row .pill:not([class*="type-"])`);
  assert.ok(pill, `the card for ${id} carries a state pill`);
  return {
    classes: [...pill.classList],
    text: pill.textContent ?? "",
    title: pill.getAttribute("title") ?? "",
  };
}

function cardMarker(doc: Document, id: string): string | null {
  const card = doc.querySelector(`.target-card[data-id="${id}"]`);
  assert.ok(card, `the board mounted a card for ${id}`);
  return card.getAttribute("data-marker");
}

test("a card whose row says incomplete_report reads the label and its hover in place of inflight", async () => {
  const { doc, close } = await mountBoard({ state: "inflight", incomplete_report: true });
  try {
    assert.deepEqual(statePill(doc, "t1"), {
      classes: ["pill", "incomplete-report"],
      text: TARGET_INCOMPLETE_REPORT_LABEL,
      title: TARGET_INCOMPLETE_REPORT_HOVER,
    });
    assert.equal(TARGET_INCOMPLETE_REPORT_LABEL, "incomplete report");
    assert.equal(
      TARGET_INCOMPLETE_REPORT_HOVER,
      "The latest report left some items unchecked, and no agent is working on this target now. " +
        "A further round can take it up, or you can mark the target completed as it stands.",
    );
    assert.equal(cardMarker(doc, "t1"), "incomplete-report");
    // The row's state is unchanged, so the in-flight card rules still apply.
    assert.equal(
      doc.querySelector('.target-card[data-id="t1"]')!.getAttribute("data-state"),
      "inflight",
    );
  } finally {
    close();
  }
});

test("an in-flight card whose row says no incomplete report, or carries no key, reads inflight", async () => {
  for (const over of [
    { state: "inflight" as const, incomplete_report: false },
    { state: "inflight" as const },
  ]) {
    const { doc, close } = await mountBoard(over);
    try {
      assert.deepEqual(statePill(doc, "t1"), {
        classes: ["pill", "state-inflight"],
        text: "inflight",
        title: TARGET_STATE_HOVERS.inflight,
      });
      assert.equal(cardMarker(doc, "t1"), null);
    } finally {
      close();
    }
  }
});

test("a marked card offers an in-flight card's controls, Mark completed among them, and no other", async () => {
  const verbsFor = async (over: Partial<TargetRow>): Promise<string[]> => {
    const { doc, close } = await mountBoard(over);
    try {
      (doc.querySelector('.target-card[data-id="t1"] [data-act="toggle"]') as HTMLElement).click();
      return lifecycleVerbs(doc, "t1");
    } finally {
      close();
    }
  };
  const marked = await verbsFor({ state: "inflight", incomplete_report: true });
  assert.deepEqual(marked, await verbsFor({ state: "inflight" }));
  assert.ok(marked.includes("complete"), "Mark completed is the way on");
});

test("a briefs_changed event reads the targets again and posts them", async () => {
  const events = new TypedEventRegistry();
  let served: Partial<TargetRow> = { state: "inflight" };
  let reads = 0;
  await openWith(
    {
      ...emptyReads,
      listTargets: async () => {
        reads += 1;
        return [targetRow(served)];
      },
    },
    undefined,
    undefined,
    events,
  );
  assert.equal(lastCard("t1")?.incompleteReport, false);
  const readsBefore = reads;
  const postsBefore = postsOfType("targets").length;
  served = { state: "inflight", incomplete_report: true };

  events.dispatch("briefs_changed", { revision: 3 });
  await new Promise((resolve) => setTimeout(resolve, 0));

  assert.ok(reads > readsBefore, "the targets were read again");
  assert.ok(postsOfType("targets").length > postsBefore, "the targets were posted");
  assert.equal(lastCard("t1")?.incompleteReport, true);
});

/** A targets read the test answers by hand, one deferred answer per call. */
function deferredTargetReads() {
  const pending: Array<{ resolve: (rows: TargetRow[]) => void; reject: (error: Error) => void }> = [];
  let immediate: TargetRow[] | null = [targetRow({ label: "first read" })];
  return {
    pending,
    stopAnsweringAtOnce: () => {
      immediate = null;
    },
    listTargets: () => {
      if (immediate) {
        return Promise.resolve(immediate);
      }
      return new Promise<TargetRow[]>((resolve, reject) => pending.push({ resolve, reject }));
    },
  };
}

test("an earlier read answering after a later one was applied changes nothing", async () => {
  const events = new TypedEventRegistry();
  const reads = deferredTargetReads();
  await openWith({ ...emptyReads, listTargets: reads.listTargets }, undefined, undefined, events);
  reads.stopAnsweringAtOnce();

  events.dispatch("briefs_changed", { revision: 3 });
  events.dispatch("briefs_changed", { revision: 4 });
  await settle();
  assert.equal(reads.pending.length, 2, "two reads are under way");
  const [earlier, later] = reads.pending;

  later.resolve([targetRow({ label: "later read" })]);
  await settle();
  assert.equal(lastCard("t1")?.label, "later read");
  earlier.resolve([targetRow({ label: "earlier read" })]);
  await settle();
  assert.equal(lastCard("t1")?.label, "later read", "the earlier answer is not applied");
});

test("an earlier read answering first is applied, and stands where the later read fails", async () => {
  const events = new TypedEventRegistry();
  const reads = deferredTargetReads();
  await openWith({ ...emptyReads, listTargets: reads.listTargets }, undefined, undefined, events);
  assert.equal(lastCard("t1")?.label, "first read");
  reads.stopAnsweringAtOnce();

  events.dispatch("briefs_changed", { revision: 3 });
  events.dispatch("briefs_changed", { revision: 4 });
  await settle();
  const [earlier, later] = reads.pending;

  earlier.resolve([targetRow({ label: "earlier read" })]);
  await settle();
  assert.equal(lastCard("t1")?.label, "earlier read");
  later.reject(new Error("the engine went away"));
  await settle();
  assert.equal(lastCard("t1")?.label, "earlier read", "the failed read leaves the earlier answer");
});

test("a briefs_changed event whose read changes no row posts nothing", async () => {
  const events = new TypedEventRegistry();
  let reads = 0;
  await openWith(
    {
      ...emptyReads,
      listTargets: async () => {
        reads += 1;
        return [targetRow({ state: "inflight", incomplete_report: false })];
      },
    },
    undefined,
    undefined,
    events,
  );
  const readsBefore = reads;
  const postsBefore = postsOfType("targets").length;

  events.dispatch("briefs_changed", { revision: 3 });
  events.dispatch("briefs_changed", { revision: 4 });
  await settle();

  assert.equal(reads, readsBefore + 2, "each event read the targets");
  assert.equal(postsOfType("targets").length, postsBefore, "an unchanged read redraws nothing");
});

test("a briefs_changed event reads the targets and nothing else", async () => {
  const events = new TypedEventRegistry();
  const calls: string[] = [];
  const reads: Record<string, unknown> = {
    ...emptyReads,
    listProposals: async () => [],
    sessions: async () => [],
  };
  const client: Record<string, unknown> = {};
  for (const [name, read] of Object.entries(reads)) {
    client[name] = (...args: unknown[]) => {
      calls.push(name);
      return (read as (...a: unknown[]) => unknown)(...args);
    };
  }
  await openWith(client, undefined, undefined, events);
  calls.length = 0;

  events.dispatch("briefs_changed", { revision: 3 });
  await settle();

  assert.deepEqual(calls, ["listTargets"]);
});

test("the dashboard engine banner carries the current refusal and clears it on recovery", async () => {
  const message = "The engine (PID 123, port 4567) did not answer. <check>";
  const view = await mountDashboard([], undefined, undefined, { lastError: message });
  const status = postsOfType("status").at(-1)!;
  view.deliver(status);
  const banner = view.doc.getElementById("banner")!;
  assert.equal(banner.hidden, false);
  assert.equal(banner.textContent, message);
  assert.equal(banner.childElementCount, 0);
  view.deliver({ ...status, lastError: undefined, connected: true });
  assert.equal(banner.hidden, true);
  assert.notEqual(banner.textContent, message);
});
