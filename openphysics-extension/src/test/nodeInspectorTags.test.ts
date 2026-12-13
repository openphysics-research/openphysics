import { recorded, resetVscodeMock, vscodeMock } from "./vscodeMock";

import { strict as assert } from "node:assert";
import * as fs from "node:fs";
import * as path from "node:path";
import test from "node:test";
import type * as vscode from "vscode";

import { BackendHttpError } from "../backendClient";
import { NodeInspectorPanel } from "../panels/nodeInspectorPanel";
import type { ExtensionSnapshot, GraphNode } from "../types";

/**
 * The Node Inspector's tag control, host side: the `add-tag` and `remove-tag`
 * messages and the client call each makes, the tags the page is offered from
 * the host's snapshot, and the skill prefix the flag hand-off line writes. The
 * client is a stub that records every call.
 */

type Call = [string, ...unknown[]];
type Post = { type: string; [key: string]: unknown };

function stubClient(options: {
  calls: Call[];
  node?: (label: string) => Promise<unknown>;
  edit?: (label: string, edit: unknown) => Promise<unknown>;
}) {
  return {
    node: async (label: string) => {
      options.calls.push(["node", label]);
      return options.node ? options.node(label) : { node: { label, status: "verified", tags: ["kept"] } };
    },
    blame: async () => undefined,
    nodeContext: async () => undefined,
    settings: async () => ({ workflow: {} }),
    listProposals: async () => [],
    editNodeTags: async (label: string, edit: unknown) => {
      options.calls.push(["editNodeTags", label, edit]);
      return options.edit ? options.edit(label, edit) : { node: { label, status: "verified" }, operation: "update" };
    },
  };
}

/** The snapshot the panel reads, which a test may replace between refreshes. */
type Holder = { snapshot?: Partial<ExtensionSnapshot> };

async function openPanel(
  client: ReturnType<typeof stubClient>,
  label: string,
  holder: Holder = {},
  highlightGraph: (labels: string[]) => void = () => undefined,
) {
  const panel = new NodeInspectorPanel(
    { extensionUri: vscodeMock.Uri.file("/tmp") } as unknown as vscode.ExtensionContext,
    async () => client as never,
    highlightGraph,
    () => undefined,
    () => undefined,
    () => undefined,
    async () => undefined,
    () => holder.snapshot as ExtensionSnapshot | undefined,
    () => undefined,
  );
  await panel.open(label);
  const view = recorded.webviewPanels.at(-1)!;
  await view.__receive({ type: "ready" });
  return { panel, view };
}

const posts = (): Post[] => recorded.posted as Post[];
const ofType = (type: string, from = 0): Post[] => posts().slice(from).filter((post) => post.type === type);

/** A promise and the function that settles it. */
function pending<T>(): { promise: Promise<T>; release: (value: T) => void } {
  let release: (value: T) => void = () => undefined;
  const promise = new Promise<T>((resolve) => { release = resolve; });
  return { promise, release };
}

const settle = () => new Promise<void>((resolve) => setImmediate(resolve));

function graphOf(nodes: Array<Partial<GraphNode>>): Partial<ExtensionSnapshot> {
  return { graph: { nodes: nodes as GraphNode[], edges: [], hierarchy: {} as never, targets: [] } };
}

test("an add-tag message calls the client once with the tags it names", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const { view } = await openPanel(stubClient({ calls }), "A");
  calls.length = 0;

  await view.__receive({ type: "add-tag", label: "A", tags: ["alpha", "beta"] });

  assert.deepEqual(calls.filter((call) => call[0] === "editNodeTags"), [
    ["editNodeTags", "A", { add: ["alpha", "beta"] }],
  ]);
});

test("a remove-tag message calls the client once with the one tag", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const { view } = await openPanel(stubClient({ calls }), "A");
  calls.length = 0;

  await view.__receive({ type: "remove-tag", label: "A", tag: "kept" });

  assert.deepEqual(calls.filter((call) => call[0] === "editNodeTags"), [
    ["editNodeTags", "A", { remove: ["kept"] }],
  ]);
});

test("a tag message for another node than the one shown calls nothing", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const { view } = await openPanel(stubClient({ calls }), "A");
  calls.length = 0;

  await view.__receive({ type: "add-tag", label: "B", tags: ["x"] });
  await view.__receive({ type: "remove-tag", tag: "kept" });

  assert.deepEqual(calls, []);
});

test("a tag message from the page a navigate is replacing calls nothing", async () => {
  // The navigate has moved the panel to B and its read of B is still out, so
  // the page still shows A and its tag messages name A.
  resetVscodeMock();
  const calls: Call[] = [];
  const reading = pending<unknown>();
  const client = stubClient({
    calls,
    node: async (label) => (label === "B" ? reading.promise : { node: { label, status: "verified", tags: [] } }),
  });
  const { view } = await openPanel(client, "A");
  calls.length = 0;

  const navigating = view.__receive({ type: "navigate", label: "B" });
  await settle();
  // Not awaited before the read is released: a handler that edited a node
  // would refresh, and that refresh waits on the same read.
  const adding = view.__receive({ type: "add-tag", label: "A", tags: ["meant for A"] });
  const removing = view.__receive({ type: "remove-tag", label: "A", tag: "kept" });
  await settle();
  reading.release({ node: { label: "B", status: "verified", tags: [] } });
  await Promise.all([navigating, adding, removing]);

  assert.deepEqual(calls.filter((call) => call[0] !== "node"), [], "neither A nor B was edited");
});

test("a refusal reaches the toast and no node message answers it", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const sentence = "add must be a list of strings.";
  const client = stubClient({
    calls,
    edit: async () => {
      throw new BackendHttpError(400, sentence, sentence);
    },
  });
  const { view } = await openPanel(client, "A");
  const before = posts().length;

  await view.__receive({ type: "add-tag", label: "A", tags: ["x"] });

  assert.deepEqual(recorded.showErrorMessage, [[`OpenPhysics node action failed: ${sentence}`]]);
  assert.deepEqual(ofType("node", before), []);
});

test("the node message after an edit is the marked one, a change of nothing too", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const client = stubClient({
    calls,
    edit: async (label) => ({ node: { label, status: "verified" }, operation: "noop" }),
  });
  const { panel, view } = await openPanel(client, "A");
  assert.deepEqual(ofType("node").map((post) => post.tagEditAnswer), [false]);
  const before = posts().length;

  // The read is the same as before the edit: the page is drawn again anyway.
  await view.__receive({ type: "add-tag", label: "A", tags: ["kept"] });

  const answers = ofType("node", before);
  assert.equal(answers.length, 1);
  assert.equal(answers[0].tagEditAnswer, true);

  // A later render is not the edit's answer.
  const later = posts().length;
  (panel as unknown as { lastRenderedKey?: string }).lastRenderedKey = undefined;
  await panel.refresh();
  assert.deepEqual(ofType("node", later).map((post) => post.tagEditAnswer), [false]);
});

/** Each node's read, its stored label being the asked one trimmed and upper-cased
 *  as the daemon normalizes a label. */
const storedNode = async (label: string) => ({ node: { label: label.trim().toUpperCase(), status: "verified", tags: ["kept"] } });

test("an edit on a node opened by a label in another spelling is answered by one marked message", async () => {
  resetVscodeMock();
  const calls: Call[] = [];
  const client = stubClient({ calls, node: storedNode });
  const { view } = await openPanel(client, "a");
  let before = posts().length;

  // The page names the stored label, `A`.
  await view.__receive({ type: "add-tag", label: "A", tags: ["x"] });

  assert.deepEqual(ofType("node", before).map((post) => post.tagEditAnswer), [true]);

  // Opened by label, with spaces around it.
  resetVscodeMock();
  const again = await openPanel(stubClient({ calls, node: storedNode }), "B");
  await again.view.__receive({ type: "load-label", label: "  a " });
  before = posts().length;

  await again.view.__receive({ type: "add-tag", label: "A", tags: ["x"] });

  assert.deepEqual(ofType("node", before).map((post) => post.tagEditAnswer), [true]);
});

test("a refused add, then a later refresh, posts an unmarked message", async () => {
  resetVscodeMock();
  const sentence = "add must be a list of strings.";
  const client = stubClient({
    calls: [],
    edit: async () => {
      throw new BackendHttpError(400, sentence, sentence);
    },
  });
  const { panel, view } = await openPanel(client, "A");
  await view.__receive({ type: "add-tag", label: "A", tags: ["x"] });
  const before = posts().length;

  (panel as unknown as { lastRenderedKey?: string }).lastRenderedKey = undefined;
  await panel.refresh();

  assert.deepEqual(ofType("node", before).map((post) => post.tagEditAnswer), [false]);
});

test("an edit that ends after a navigation posts no marked message, and the other node's page is unmarked", async () => {
  resetVscodeMock();
  const editing = pending<unknown>();
  const client = stubClient({ calls: [], edit: () => editing.promise });
  const { view } = await openPanel(client, "A");
  const before = posts().length;

  const adding = view.__receive({ type: "add-tag", label: "A", tags: ["x"] });
  await settle();
  await view.__receive({ type: "navigate", label: "B" });
  editing.release({ node: { label: "A", status: "verified" }, operation: "update" });
  await adding;

  const pages = ofType("node", before);
  assert.ok(pages.length > 0, "the navigation drew B");
  assert.deepEqual(pages.map((post) => [(post.detail as { node: { label: string } }).node.label, post.tagEditAnswer]),
    pages.map(() => ["B", false]));
});

test("a navigation and an Open by label clear a mark that stands", async () => {
  for (const move of [{ type: "navigate", label: "B" }, { type: "load-label", label: " B " }]) {
    // The edit's own refresh is still reading the node when the user moves on,
    // so the mark it set has answered nothing yet.
    resetVscodeMock();
    const reading = pending<unknown>();
    let readsOfA = 0;
    const client = stubClient({
      calls: [],
      node: async (label) => (label === "A" && ++readsOfA === 2 ? reading.promise : storedNode(label)),
    });
    const { view } = await openPanel(client, "A");
    const before = posts().length;

    const adding = view.__receive({ type: "add-tag", label: "A", tags: ["x"] });
    await settle();
    await view.__receive(move);
    reading.release({ node: { label: "A", status: "verified", tags: ["kept", "x"] } });
    await adding;

    const pages = ofType("node", before);
    assert.ok(pages.length > 0, `${move.type} drew B`);
    assert.deepEqual(pages.map((post) => [(post.detail as { node: { label: string } }).node.label, post.tagEditAnswer]),
      pages.map(() => ["B", false]), move.type);
  }
});

test("a refresh that throws after an edit leaves the next message unmarked", async () => {
  resetVscodeMock();
  let readsOfA = 0;
  const client = stubClient({
    calls: [],
    node: async (label) => {
      if (++readsOfA === 2) throw new Error("the node read failed");
      return storedNode(label);
    },
  });
  const { panel, view } = await openPanel(client, "A");

  await view.__receive({ type: "add-tag", label: "A", tags: ["x"] });

  assert.deepEqual(recorded.showErrorMessage, [["OpenPhysics node action failed: the node read failed"]]);
  const before = posts().length;
  (panel as unknown as { lastRenderedKey?: string }).lastRenderedKey = undefined;
  await panel.refresh();
  assert.deepEqual(ofType("node", before).map((post) => post.tagEditAnswer), [false]);
});

test("after the panel is closed and opened again the offered tags are sent again", async () => {
  resetVscodeMock();
  const holder: Holder = { snapshot: graphOf([{ label: "A", status: "verified", tags: ["alpha"] }]) };
  const { panel, view } = await openPanel(stubClient({ calls: [] }), "A", holder);
  assert.deepEqual(ofType("offered-tags").map((post) => post.tags), [["alpha"]]);

  view.dispose();
  const before = posts().length;
  await panel.open("A");
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });

  assert.notEqual(recorded.webviewPanels.at(-1), view, "a new page");
  assert.deepEqual(ofType("offered-tags", before).map((post) => post.tags), [["alpha"]]);
});

test("the graph is asked to show the node on open, on navigate and on Open by label, and by no refresh", async () => {
  resetVscodeMock();
  const highlighted: string[][] = [];
  const { panel, view } = await openPanel(stubClient({ calls: [], node: storedNode }), "A", {}, (labels) => {
    highlighted.push([...labels]);
  });
  assert.deepEqual(highlighted, [["A"]]);

  (panel as unknown as { lastRenderedKey?: string }).lastRenderedKey = undefined;
  await panel.refresh();
  await view.__receive({ type: "add-tag", label: "A", tags: ["x"] });
  assert.deepEqual(highlighted, [["A"]], "a refresh and an edit's refresh move nothing");

  await view.__receive({ type: "navigate", label: "B" });
  await view.__receive({ type: "load-label", label: " C " });
  (panel as unknown as { lastRenderedKey?: string }).lastRenderedKey = undefined;
  await panel.refresh();

  assert.deepEqual(highlighted, [["A"], ["B"], ["C"]]);
});

test("extension.ts builds the inspector with the host's snapshot before its last argument", () => {
  const source = fs.readFileSync(path.join(process.cwd(), "src", "extension.ts"), "utf8");
  const start = source.indexOf("nodeInspectorPanel = new NodeInspectorPanel(");
  assert.notEqual(start, -1, "the inspector's construction not found in extension.ts");
  const lines = source.slice(start, source.indexOf("\n  );", start)).trim().split("\n")
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith("//"));
  assert.deepEqual(lines.slice(-2), ["() => state?.snapshot(),", "forgetDeletedInspection,"]);
});

test("the offered tags are the snapshot's stable nodes' tags, most used first", async () => {
  resetVscodeMock();
  const holder: Holder = {
    snapshot: graphOf([
      { label: "A", status: "verified", tags: ["alpha", "TTbar"] },
      { label: "B", status: "provisional", tags: ["alpha", "own", "ttbar"] },
      { label: "draft:P", status: "prenode", tags: ["drafted", "drafted-too"] },
      { label: "C", status: "locked" },
    ]),
  };
  await openPanel(stubClient({ calls: [] }), "A", holder);

  // The draft's tags are not counted, a node without tags has none, and ties
  // are ordered by tag, as the graph viewer's tag lens orders them.
  assert.deepEqual(ofType("offered-tags").map((post) => post.tags), [["alpha", "TTbar", "own", "ttbar"]]);
});

test("a snapshot with no graph offers none", async () => {
  resetVscodeMock();
  await openPanel(stubClient({ calls: [] }), "A", { snapshot: { connected: true } });

  assert.deepEqual(ofType("offered-tags").map((post) => post.tags), [[]]);
});

test("a snapshot that changes sends the new list and no node message; one that does not sends nothing", async () => {
  resetVscodeMock();
  const holder: Holder = { snapshot: graphOf([{ label: "A", status: "verified", tags: ["alpha"] }]) };
  const { panel } = await openPanel(stubClient({ calls: [] }), "A", holder);
  assert.deepEqual(ofType("offered-tags").map((post) => post.tags), [["alpha"]]);
  let before = posts().length;

  holder.snapshot = graphOf([
    { label: "A", status: "verified", tags: ["alpha"] },
    { label: "B", status: "verified", tags: ["beta"] },
  ]);
  await panel.refresh();

  assert.deepEqual(posts().slice(before), [{ type: "offered-tags", tags: ["alpha", "beta"] }]);
  before = posts().length;

  holder.snapshot = graphOf([
    { label: "B", status: "verified", tags: ["beta"] },
    { label: "A", status: "verified", tags: ["alpha"] },
  ]);
  await panel.refresh();

  assert.deepEqual(posts().slice(before), []);
});

test("the node message carries the provider's skill prefix", async () => {
  const cases: Array<[string, Partial<ExtensionSnapshot> | undefined, string]> = [
    // An OpenCode 1 install: the served prefix wins over the table's `@`.
    ["served", { provider: { provider: "opencode", capabilities: { skill_command_prefix: "/" } } as never }, "/"],
    // An older daemon serves none, and the table answers.
    ["from the table", { provider: { provider: "codex", capabilities: {} } as never }, "$"],
    // No provider known: no prefix.
    ["none", undefined, ""],
  ];
  for (const [name, snapshot, prefix] of cases) {
    resetVscodeMock();
    await openPanel(stubClient({ calls: [] }), "A", { snapshot });
    assert.deepEqual(ofType("node").map((post) => post.skillPrefix), [prefix], name);
  }
});

test("a changed prefix renders the page again", async () => {
  resetVscodeMock();
  const holder: Holder = { snapshot: { provider: { provider: "claude_code", capabilities: {} } as never } };
  const { panel } = await openPanel(stubClient({ calls: [] }), "A", holder);
  const before = posts().length;

  holder.snapshot = { provider: { provider: "codex", capabilities: {} } as never };
  await panel.refresh();

  assert.deepEqual(ofType("node", before).map((post) => post.skillPrefix), ["$"]);
});
