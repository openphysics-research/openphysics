import { recorded, resetVscodeMock, responses, vscodeMock } from "./vscodeMock";

import { strict as assert } from "node:assert";
import * as fs from "node:fs";
import * as path from "node:path";
import test from "node:test";
import type * as vscode from "vscode";

import { BackendClient, BackendHttpError } from "../backendClient";
import { NodeInspectorPanel, forgetDeletedInspection, nodeDeleteConfirmation } from "../panels/nodeInspectorPanel";
import { initRevivalSubjects, rememberRevivalSubject, revivalSubject } from "../panels/revivalSubject";
import type { NodeDeleteInventory, NodeDeleteResult } from "../types";

/**
 * The Node Inspector's Delete action: the delete route's dry run, a modal
 * confirmation built from its inventory, the dry run again, the delete, and
 * what the panel does after it. The client is a stub that records every call.
 */

type Call = [string, ...unknown[]];

function stubClient(options: {
  /** The dry run's answer; `call` counts the dry runs made so far. */
  preview: (label: string, call: number) => Promise<NodeDeleteInventory>;
  calls: Call[];
  node?: (label: string) => Promise<unknown>;
  remove?: (label: string) => Promise<NodeDeleteResult>;
}) {
  let previews = 0;
  return {
    node: async (label: string) => {
      options.calls.push(["node", label]);
      return options.node ? options.node(label) : { node: { label, status: "verified" } };
    },
    blame: async () => undefined,
    nodeContext: async () => undefined,
    settings: async () => ({ workflow: {} }),
    listProposals: async () => [],
    previewNodeDelete: async (label: string) => {
      options.calls.push(["previewNodeDelete", label]);
      return options.preview(label, previews++);
    },
    deleteNode: async (label: string, repair: boolean) => {
      options.calls.push(["deleteNode", label, repair]);
      return options.remove
        ? options.remove(label)
        : { deleted_label: label, affected_dependents: [], warnings: [] };
    },
  };
}

async function openPanel(
  client: ReturnType<typeof stubClient>,
  label: string,
  deleted: string[],
) {
  const panel = new NodeInspectorPanel(
    { extensionUri: vscodeMock.Uri.file("/tmp") } as unknown as vscode.ExtensionContext,
    async () => client as never,
    () => undefined,
    () => undefined,
    () => undefined,
    () => undefined,
    async () => undefined,
    () => undefined,
    (gone) => deleted.push(gone),
  );
  await panel.open(label);
  const view = recorded.webviewPanels.at(-1)!;
  await view.__receive({ type: "ready" });
  return { panel, view };
}

const lastPost = () => recorded.posted.at(-1) as { type: string; detail?: { node?: { label?: string } } };

const inventory = (overrides: Partial<NodeDeleteInventory> = {}): NodeDeleteInventory => ({
  dry_run: true,
  label: "A",
  dependents: [],
  downstream: 0,
  ...overrides,
});

/** The click the page's Delete button posts: it names the node the page shows. */
const click = (label = "A") => ({ type: "delete-node", label });

/** A promise and the function that settles it. */
function pending<T>(): { promise: Promise<T>; release: (value: T) => void } {
  let release: (value: T) => void = () => undefined;
  const promise = new Promise<T>((resolve) => { release = resolve; });
  return { promise, release };
}

/** Lets every handler waiting on a settled promise run to its next wait. */
const settle = () => new Promise<void>((resolve) => setImmediate(resolve));

test("the inspector clears the painted concern and shows the complete receipt", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const client = {
    ...stubClient({
      calls, preview: async () => inventory(),
      node: async (label) => ({ node: { label, status: "provisional", flagged: true, flag_source: "direct" }, flag_token: "replacement" }),
    }),
    unflagNode: async (...args: unknown[]) => {
      calls.push(["unflag", ...args]);
      return { clear: { outcome: "cleared", flag_inherited_from: "TIP", released: ["B", "C", "D"], unflagged: ["B", "C"], reopened: ["B"] } };
    },
  };
  const { view } = await openPanel(client, "A", []);
  await view.__receive({ type: "clear-flag", label: "B", flag_token: "painted" });
  await view.__receive({ type: "clear-flag", label: "A", flag_token: null });
  assert.equal(calls.find(([kind]) => kind === "unflag"), undefined);
  await view.__receive({ type: "clear-flag", label: "A", flag_token: "painted" });
  assert.deepEqual(calls.find(([kind]) => kind === "unflag"), ["unflag", "A", undefined, "painted"]);
  const receipt = String(recorded.showInformationMessage.at(-1)?.[0]);
  assert.match(receipt, /Released 3 descendants.*2 of them unflagged.*reopening 1.*inherits a flag from TIP/);
});

test("the inspector can still clear an older engine's flagged prenode", async () => {
  resetVscodeMock();
  const requests: Array<{ path: string; method: string | undefined; body: BodyInit | null | undefined }> = [];
  let flagged = true;
  const http = new BackendClient("http://127.0.0.1", {
    fetchImpl: async (url, init) => {
      requests.push({ path: new URL(String(url)).pathname, method: init?.method, body: init?.body });
      flagged = false;
      return Response.json({ node: { label: "draft:OLD", flagged } });
    },
  });
  const client = {
    ...stubClient({
      calls: [], preview: async () => inventory(),
      node: async (label) => ({ node: { label, status: "prenode", flagged } }),
    }),
    unflagNode: http.unflagNode.bind(http),
  };
  const { view } = await openPanel(client, "draft:OLD", []);
  await view.__receive({ type: "clear-flag", label: "draft:OLD", flag_token: null });
  assert.deepEqual(requests, [{ path: "/node/draft%3AOLD/unflag", method: "POST", body: undefined }]);
  const detail = recorded.posted.filter((message: any) => message.type === "node").at(-1) as any;
  assert.equal(detail.detail.node.flagged, false);
});

test("duplicate legacy clears cannot remove a replacement between requests", async () => {
  resetVscodeMock();
  const release = pending<void>();
  const calls: string[] = [];
  let standing = "old";
  const client = {
    ...stubClient({ calls: [], preview: async () => inventory() }),
    unflagNode: async (label: string) => {
      calls.push(label);
      if (calls.length === 1) {
        standing = "";
        await release.promise;
      } else {
        standing = "";
      }
    },
  };
  const { view } = await openPanel(client, "A", []);
  const message = { type: "clear-flag", label: "A", flag_token: null };
  const first = view.__receive(message);
  await settle();
  standing = "replacement";
  await view.__receive(message);
  release.release();
  await first;
  assert.deepEqual(calls, ["A"]);
  assert.equal(standing, "replacement");
});

test("Update Flag retains the painted subject through its reason prompt", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const reason = pending<string>();
  const client = {
    ...stubClient({ calls: [], preview: async () => inventory() }),
    flagNode: async (...args: unknown[]) => { calls.push(["flag", ...args]); },
  };
  const { panel, view } = await openPanel(client, "A", []);
  await view.__receive({ type: "flag", label: "B" });
  assert.equal(recorded.showInputBox.length, 0);
  responses.showInputBox.push(reason.promise);
  const sent = view.__receive({ type: "flag", label: "A" });
  await settle();
  await panel.open("B");
  reason.release("repair A");
  await sent;
  assert.deepEqual(calls, [["flag", "A", "repair A"]]);
});

test("the inspector confirms a project-wide sweep only before agent clearing first becomes effective", async () => {
  resetVscodeMock();
  const writes: boolean[] = [];
  let fullAuto = false;
  const client = {
    ...stubClient({ calls: [], preview: async () => inventory() }),
    settings: async () => ({ workflow: { full_auto: fullAuto } }),
    updateAgentFlagClearing: async (enabled: boolean) => { writes.push(enabled); return {}; },
  };
  const { view } = await openPanel(client, "A", []);
  const click = { type: "toggle-flag-clearing", enabled: true };
  await view.__receive(click);
  assert.deepEqual(writes, []);
  assert.match(JSON.stringify(recorded.showWarningMessage.at(-1)), /Across this project/);
  responses.showWarningMessage.push("Enable and sweep");
  await view.__receive(click);
  assert.deepEqual(writes, [true]);
  fullAuto = true;
  await view.__receive(click);
  assert.deepEqual(writes, [true, true]);
  assert.equal(recorded.showWarningMessage.length, 2);
});

test("a refused dry run is shown as the route gives it, and nothing else is called", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const sentence = "A is locked, and a locked node is not deleted. It has to be unlocked first.";
  const client = stubClient({
    calls,
    preview: async () => {
      throw new BackendHttpError(400, sentence, sentence);
    },
  });
  const deleted: string[] = [];
  const { view } = await openPanel(client, "A", deleted);
  calls.length = 0;

  await view.__receive(click());

  assert.deepEqual(calls, [["previewNodeDelete", "A"]]);
  assert.deepEqual(recorded.showErrorMessage, [[`OpenPhysics node action failed: ${sentence}`]]);
  assert.equal(recorded.showWarningMessage.length, 0, "no confirmation for a refused delete");
  assert.deepEqual(deleted, []);
});

test("a node with no dependents is deleted with repair false once the user confirms", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const client = stubClient({ calls, preview: async () => inventory() });
  const deleted: string[] = [];
  const { view } = await openPanel(client, "A", deleted);
  responses.showWarningMessage.push("Delete");
  calls.length = 0;

  await view.__receive(click());

  assert.deepEqual(recorded.showWarningMessage, [[
    "Delete A?",
    {
      modal: true,
      detail:
        "The node is removed from the graph with its notes, annotations, provenance records and pending proposals. This cannot be undone.",
    },
    "Delete",
  ]]);
  assert.deepEqual(calls, [["previewNodeDelete", "A"], ["previewNodeDelete", "A"], ["deleteNode", "A", false]]);
  assert.deepEqual(recorded.showInformationMessage, [["Deleted A."]]);
  assert.equal(lastPost().type, "empty", "the panel shows no node");
  assert.deepEqual(deleted, ["A"], "the kept label is cleared");
});

test("a node with dependents is confirmed from the inventory and deleted with repair true", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const client = stubClient({
    calls,
    preview: async () =>
      inventory({
        dependents: [
          { label: "B", status: "verified" },
          { label: "P", status: "provisional" },
          { label: "draft:LIVE", status: "prenode" },
        ],
        downstream: 4,
      }),
  });
  const deleted: string[] = [];
  const { view } = await openPanel(client, "A", deleted);
  responses.showWarningMessage.push("Delete");
  calls.length = 0;

  await view.__receive(click());

  const [message, options, button] = recorded.showWarningMessage[0] as [string, { modal: boolean; detail: string }, string];
  assert.equal(message, "Delete A?");
  assert.equal(button, "Delete");
  assert.equal(options.modal, true);
  assert.equal(
    options.detail,
    "3 nodes depend on it: B, P, draft:LIVE. Each loses this dependency. " +
      "The graph nodes among them lose their review pass and are flagged, with every graph node " +
      "downstream of them (4 more); the nodes directly below them lose their review pass too, and " +
      "verified nodes among all these return to provisional. " +
      "The node goes with its notes, annotations, provenance records and pending proposals. " +
      "This cannot be undone.",
  );
  assert.deepEqual(calls, [["previewNodeDelete", "A"], ["previewNodeDelete", "A"], ["deleteNode", "A", true]]);
  assert.deepEqual(deleted, ["A"]);
});

test("a dismissed confirmation deletes nothing and keeps the panel and its label", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const client = stubClient({
    calls,
    preview: async () => inventory({ dependents: [{ label: "B", status: "verified" }], downstream: 0 }),
  });
  const deleted: string[] = [];
  const { view } = await openPanel(client, "A", deleted);
  const postsBefore = recorded.posted.length;
  calls.length = 0;

  await view.__receive(click());

  assert.equal(recorded.showWarningMessage.length, 1);
  assert.deepEqual(calls, [["previewNodeDelete", "A"]]);
  assert.equal(recorded.showInformationMessage.length, 0);
  assert.equal(recorded.posted.length, postsBefore, "nothing reposted");
  assert.deepEqual(deleted, []);
});

test("the delete message names the drafts in the committed result", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const client = stubClient({
    calls,
    preview: async () => inventory({ dependents: [{ label: "draft:PREVIEW", status: "prenode" }] }),
    remove: async () => ({
      deleted_label: "A", affected_dependents: [], affected_drafts: ["draft:FIRST", "draft:SECOND"],
      warnings: [],
    }),
  });
  const { view } = await openPanel(client, "A", []);
  responses.showWarningMessage.push("Delete");

  await view.__receive(click());

  assert.deepEqual(recorded.showInformationMessage, [
    ["Deleted A. Removed this dependency from draft:FIRST, draft:SECOND."],
  ]);
});

test("a click for another node than the one the panel shows is dropped", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const client = stubClient({ calls, preview: async (label) => inventory({ label }) });
  const deleted: string[] = [];
  const { view } = await openPanel(client, "A", deleted);
  calls.length = 0;

  await view.__receive(click("B"));
  await view.__receive({ type: "delete-node" });

  assert.deepEqual(calls, []);
  assert.equal(recorded.showWarningMessage.length, 0);
  assert.deepEqual(deleted, []);
});

test("a click from the page a navigate is replacing is dropped", async () => {
  // The navigate has moved the panel to B and its read of B is still out, so
  // the page still shows A and its Delete names A.
  resetVscodeMock();
  const calls: Call[] = [];
  const reading = pending<unknown>();
  const client = stubClient({
    calls,
    preview: async (label) => inventory({ label }),
    node: async (label) => (label === "B" ? reading.promise : { node: { label, status: "verified" } }),
  });
  const deleted: string[] = [];
  const { view } = await openPanel(client, "A", deleted);
  responses.showWarningMessage.push("Delete");
  calls.length = 0;

  const navigating = view.__receive({ type: "navigate", label: "B" });
  await settle();
  await view.__receive(click("A"));
  reading.release({ node: { label: "B", status: "verified" } });
  await navigating;

  assert.deepEqual(calls.filter((call) => call[0] !== "node"), [], "neither A nor B was asked about");
  assert.equal(recorded.showWarningMessage.length, 0);
  assert.equal(lastPost().detail?.node?.label, "B");
});

test("a second click while a Delete is under way is dropped", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const first = pending<NodeDeleteInventory>();
  const client = stubClient({
    calls,
    preview: (_label, call) => (call === 0 ? first.promise : Promise.resolve(inventory())),
  });
  const deleted: string[] = [];
  const { view } = await openPanel(client, "A", deleted);
  calls.length = 0;

  // The first Delete's dry run is out when the second click comes; its dialog
  // is then dismissed.
  const deleting = view.__receive(click());
  await settle();
  await view.__receive(click());
  first.release(inventory());
  await deleting;

  assert.equal(recorded.showWarningMessage.length, 1, "one dialog");
  assert.deepEqual(calls, [["previewNodeDelete", "A"]]);

  // Once it is over, the next click is taken.
  responses.showWarningMessage.push("Delete");
  await view.__receive(click());

  assert.equal(recorded.showWarningMessage.length, 2);
  assert.deepEqual(calls, [
    ["previewNodeDelete", "A"],
    ["previewNodeDelete", "A"],
    ["previewNodeDelete", "A"],
    ["deleteNode", "A", false],
  ]);
  assert.deepEqual(deleted, ["A"]);
});

test("a dependent that arrives while the dialog is open is put to the user before the delete", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const late = inventory({ dependents: [{ label: "LATE", status: "provisional" }], downstream: 0 });
  const client = stubClient({
    calls,
    preview: async (_label, call) => (call === 0 ? inventory() : late),
  });
  const deleted: string[] = [];
  const { view } = await openPanel(client, "A", deleted);
  responses.showWarningMessage.push("Delete", "Delete");
  calls.length = 0;

  await view.__receive(click());

  const details = recorded.showWarningMessage.map((args) => (args[1] as { detail: string }).detail);
  assert.deepEqual(details, [
    "The node is removed from the graph with its notes, annotations, provenance records and pending proposals. This cannot be undone.",
    nodeDeleteConfirmation(late).detail,
  ]);
  assert.match(details[1], /^1 node depends on it: LATE\. /);
  assert.deepEqual(calls, [
    ["previewNodeDelete", "A"],
    ["previewNodeDelete", "A"],
    ["previewNodeDelete", "A"],
    ["deleteNode", "A", true],
  ]);
  assert.deepEqual(deleted, ["A"]);
});

test("a dependent that arrives while the dialog is open and is then declined deletes nothing", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const client = stubClient({
    calls,
    preview: async (_label, call) =>
      call === 0 ? inventory() : inventory({ dependents: [{ label: "LATE", status: "verified" }] }),
  });
  const deleted: string[] = [];
  const { view } = await openPanel(client, "A", deleted);
  responses.showWarningMessage.push("Delete");
  calls.length = 0;

  await view.__receive(click());

  assert.equal(recorded.showWarningMessage.length, 2);
  assert.deepEqual(calls, [["previewNodeDelete", "A"], ["previewNodeDelete", "A"]]);
  assert.deepEqual(deleted, []);
});

test("a navigate while the dry run is out leaves the delete on the first node and the panel on the second", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const first = pending<NodeDeleteInventory>();
  const client = stubClient({
    calls,
    preview: (_label, call) => (call === 0 ? first.promise : Promise.resolve(inventory())),
  });
  const deleted: string[] = [];
  const { view } = await openPanel(client, "A", deleted);
  responses.showWarningMessage.push("Delete");
  calls.length = 0;

  const deleting = view.__receive(click());
  await view.__receive({ type: "navigate", label: "B" });
  first.release(inventory());
  await deleting;

  assert.deepEqual(
    calls.filter((call) => call[0] !== "node"),
    [["previewNodeDelete", "A"], ["previewNodeDelete", "A"], ["deleteNode", "A", false]],
  );
  assert.equal((recorded.showWarningMessage[0] as unknown[])[0], "Delete A?");
  const post = lastPost();
  assert.equal(post.type, "node", "the panel still shows the node the user went on to");
  assert.equal(post.detail?.node?.label, "B");
  assert.deepEqual(deleted, ["A"]);
});

test("a navigate while the delete is out leaves the panel on the node the user went on to", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const removing = pending<NodeDeleteResult>();
  const client = stubClient({
    calls,
    preview: async () => inventory(),
    remove: () => removing.promise,
  });
  const deleted: string[] = [];
  const { view } = await openPanel(client, "A", deleted);
  responses.showWarningMessage.push("Delete");
  calls.length = 0;

  const deleting = view.__receive(click());
  await settle();
  assert.deepEqual(calls.at(-1), ["deleteNode", "A", false], "the delete is out");
  await view.__receive({ type: "navigate", label: "B" });
  removing.release({ deleted_label: "A", affected_dependents: [], warnings: [] });
  await deleting;

  assert.deepEqual(recorded.showInformationMessage, [["Deleted A."]]);
  const post = lastPost();
  assert.equal(post.type, "node");
  assert.equal(post.detail?.node?.label, "B");
  assert.deepEqual(deleted, ["A"]);
});

// A handler that awaited the message would never settle: the timeout makes that
// a failure rather than a hung run.
test("the line after the delete is not awaited", { timeout: 5000 }, async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const client = stubClient({ calls, preview: async () => inventory() });
  const deleted: string[] = [];
  const { view } = await openPanel(client, "A", deleted);
  responses.showWarningMessage.push("Delete");
  const original = vscodeMock.window.showInformationMessage;
  // A message the user has not dismissed yet: its promise never settles.
  vscodeMock.window.showInformationMessage = (...args: unknown[]) => {
    recorded.showInformationMessage.push(args);
    return new Promise(() => undefined);
  };
  try {
    await view.__receive(click());
  } finally {
    vscodeMock.window.showInformationMessage = original;
  }

  assert.deepEqual(recorded.showInformationMessage, [["Deleted A."]]);
  assert.equal(lastPost().type, "empty");
});

test("the kept label is cleared where it is the deleted node, and kept otherwise", () => {
  const stored = new Map<string, unknown>();
  initRevivalSubjects({
    get: (key: string) => stored.get(key),
    update: async (key: string, value: unknown) => {
      stored.set(key, value);
    },
    keys: () => [...stored.keys()],
  } as unknown as vscode.Memento);

  rememberRevivalSubject(NodeInspectorPanel.viewType, "B");
  forgetDeletedInspection("A");
  assert.equal(revivalSubject<string>(NodeInspectorPanel.viewType), "B");

  rememberRevivalSubject(NodeInspectorPanel.viewType, "A");
  forgetDeletedInspection("A");
  assert.equal(revivalSubject<string>(NodeInspectorPanel.viewType), undefined);
});

test("the inspector is built with the callback that clears the kept label", () => {
  const source = fs.readFileSync(path.join(process.cwd(), "src", "extension.ts"), "utf8");
  const start = source.indexOf("nodeInspectorPanel = new NodeInspectorPanel(");
  assert.notEqual(start, -1, "the inspector's construction not found in extension.ts");
  const construction = source.slice(start, source.indexOf("\n  );", start));
  const lastArgument = construction.trim().split("\n").at(-1)!.trim();
  assert.equal(lastArgument, "forgetDeletedInspection,");
});

test("the confirmation's detail takes its forms from the inventory", () => {
  const detail = (overrides: Partial<NodeDeleteInventory>) => nodeDeleteConfirmation(inventory(overrides)).detail;
  const several = [{ label: "B", status: "verified" }, { label: "C", status: "provisional" }];
  const one = [{ label: "B", status: "verified" }];
  const last = "The node goes with its notes, annotations, provenance records and pending proposals. This cannot be undone.";

  assert.equal(
    detail({ dependents: several, downstream: 0 }),
    "2 nodes depend on it: B, C. Each loses this dependency. The graph nodes among them lose their " +
      `review pass and are flagged; verified nodes among these return to provisional. ${last}`,
  );
  assert.equal(
    detail({ dependents: one, downstream: 2 }),
    "1 node depends on it: B. It loses this dependency. The graph node among them loses its review " +
      "pass and is flagged, with every graph node downstream of it (2 more); the nodes directly below " +
      `it lose their review pass too, and verified nodes among all these return to provisional. ${last}`,
  );
  assert.equal(
    detail({ dependents: one, downstream: 0 }),
    "1 node depends on it: B. It loses this dependency. The graph node among them loses its review " +
      `pass and is flagged; verified nodes among these return to provisional. ${last}`,
  );
  // A node only an open draft declares: no graph node among them.
  assert.equal(
    detail({ dependents: [{ label: "draft:LIVE", status: "prenode" }], downstream: 0 }),
    `1 node depends on it: draft:LIVE. It loses this dependency. ${last}`,
  );
  // Past ten labels the rest are counted, as the delete's refusal counts them.
  const eleven = Array.from({ length: 11 }, (_, index) => ({ label: `D${String(index).padStart(2, "0")}`, status: "provisional" }));
  assert.match(
    detail({ dependents: eleven, downstream: 0 }),
    /^11 nodes depend on it: D00, D01, D02, D03, D04, D05, D06, D07, D08, D09 and 1 more\. Each loses/,
  );
  assert.equal(nodeDeleteConfirmation(inventory({ label: "STORED" })).message, "Delete STORED?");
});

test("Resolve Draft sends the state and the note, the two fields the engine takes", async () => {
  resetVscodeMock();
  const sent: unknown[][] = [];
  const client = {
    ...stubClient({ calls: [], preview: async () => inventory() }),
    markDraftResolution: async (handle: string, payload: unknown) => { sent.push([handle, payload]); return {}; },
  };
  const { view } = await openPanel(client, "draft:P", []);
  for (const state of ["resolved", "abandoned"]) {
    responses.showQuickPick.push(state);
    responses.showInputBox.push("superseded by LEMMA_A");
    await view.__receive({ type: "draft-resolution" });
  }
  assert.deepEqual(sent, [
    ["draft:P", { resolution_state: "resolved", note: "superseded by LEMMA_A" }],
    ["draft:P", { resolution_state: "abandoned", note: "superseded by LEMMA_A" }],
  ]);
  assert.equal(recorded.showInputBox.length, 2);
});

test("Escape on the resolution note sends nothing; Enter on an empty note sends the state alone", async () => {
  resetVscodeMock();
  const sent: unknown[][] = [];
  const client = {
    ...stubClient({ calls: [], preview: async () => inventory() }),
    markDraftResolution: async (handle: string, payload: unknown) => { sent.push([handle, payload]); return {}; },
  };
  const { view } = await openPanel(client, "draft:P", []);

  // Escape: the input box resolves undefined.
  responses.showQuickPick.push("abandoned");
  await view.__receive({ type: "draft-resolution" });
  assert.equal(recorded.showInputBox.length, 1, "the note was asked for");
  assert.deepEqual(sent, [], "a cancelled note leaves the draft as it was");

  // Enter with nothing typed: the input box resolves the empty string.
  responses.showQuickPick.push("abandoned");
  responses.showInputBox.push("");
  await view.__receive({ type: "draft-resolution" });
  assert.deepEqual(sent, [["draft:P", { resolution_state: "abandoned", note: "" }]]);
});
