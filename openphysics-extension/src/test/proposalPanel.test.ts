// Importing the vscode double first installs the `require("vscode")` hook
// before proposalPanel (which imports vscode) loads below.
import { recorded, resetVscodeMock, responses } from "./vscodeMock";
import { ProposalPanel } from "../panels/proposalPanel";

import { strict as assert } from "node:assert";
import { test } from "node:test";
import * as vscode from "vscode";
import type { NodeEditProposal } from "../types";
import { JSDOM } from "jsdom";
import { BackendHttpError } from "../backendClient";
import { installKatexStub } from "./katexStub";
import { installSmartFieldRuntime } from "./smartFieldRuntime";

function proposal(over: Partial<NodeEditProposal> = {}): NodeEditProposal {
  return {
    id: 3,
    subject_kind: "node",
    subject: "HORIZON_AREA",
    subject_label_snapshot: "HORIZON_AREA",
    proposer: "Curator",
    rationale: "factor of four",
    created_at: "2026-08-31T10:00:00Z",
    stale: false,
    proposed: { content: "new" },
    current: { content: "old" },
    ...over,
  };
}

async function openWith(client: Record<string, unknown>): Promise<ProposalPanel> {
  resetVscodeMock();
  const panel = new ProposalPanel(
    { extensionUri: vscode.Uri.file("/ext") } as unknown as vscode.ExtensionContext,
    async () => client as never,
    () => undefined,
  );
  await panel.open();
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  return panel;
}

function send(message: unknown): Promise<void> {
  return recorded.webviewPanels.at(-1)!.__receive(message);
}

function postsOfType(type: string): Array<Record<string, unknown>> {
  return recorded.posted.filter(
    (m): m is Record<string, unknown> => (m as { type?: string })?.type === type,
  );
}

test("the panel posts the proposals it read, diffed and structured", async () => {
  await openWith({ listProposals: async () => [proposal()] });
  const cards = postsOfType("proposals").at(-1)!.proposals as Array<Record<string, unknown>>;
  assert.equal(cards.length, 1);
  assert.equal(cards[0].id, 3);
  assert.equal(cards[0].subject_label_snapshot, "HORIZON_AREA");
  assert.deepEqual(cards[0].fields, [
    { field: "content", blocks: [
      { kind: "del", text: "old", fragments: [{ kind: "text", text: "old", changes: [{ start: 0, end: 3 }] }] },
      { kind: "add", text: "new", fragments: [{ kind: "text", text: "new", changes: [{ start: 0, end: 3 }] }] },
    ] },
  ]);
});

test("accept calls the daemon and re-reads the queue", async () => {
  let accepted: number | null = null;
  let reads = 0;
  await openWith({
    listProposals: async () => {
      reads += 1;
      return accepted === null ? [proposal()] : [];
    },
    acceptProposal: async (id: number) => {
      accepted = id;
      return { ok: true };
    },
  });
  const before = reads;
  await send({ type: "accept", id: 3 });

  assert.equal(accepted, 3);
  assert.ok(reads > before, "the settled queue was re-read");
  assert.deepEqual(postsOfType("proposals").at(-1)!.proposals, []);
  assert.equal(postsOfType("proposal-error").length, 0);
});

test("a refused accept lands in the card, after the refresh that would wipe it", async () => {
  await openWith({
    listProposals: async () => [proposal({ stale: true })],
    acceptProposal: async () => ({
      ok: false as const,
      errors: [{ message: "the subject moved since this was proposed" }],
    }),
  });
  await send({ type: "accept", id: 3 });

  const errors = postsOfType("proposal-error");
  assert.equal(errors.length, 1);
  assert.equal(errors[0].id, 3);
  assert.match(String(errors[0].message), /subject moved/);
  // The refusal is posted last, so the re-render that precedes it cannot wipe it.
  assert.equal((recorded.posted.at(-1) as { type?: string }).type, "proposal-error");
});

test("reject collects an optional reason and sends it", async () => {
  const calls: Array<[number, string | undefined]> = [];
  await openWith({
    listProposals: async () => [proposal()],
    rejectProposal: async (id: number, reason?: string) => {
      calls.push([id, reason]);
      return { ok: true as const };
    },
  });
  responses.showInputBox.push("  not how the identity is stated  ");
  await send({ type: "reject", id: 3 });
  responses.showInputBox.push("");
  await send({ type: "reject", id: 3 });

  assert.deepEqual(calls, [[3, "not how the identity is stated"], [3, undefined]]);
});

test("dismissing the reason box cancels the reject entirely", async () => {
  let rejected = false;
  await openWith({
    listProposals: async () => [proposal()],
    rejectProposal: async () => {
      rejected = true;
      return { ok: true as const };
    },
  });
  // An empty response queue resolves to undefined — Escape on the input box.
  await send({ type: "reject", id: 3 });

  assert.equal(rejected, false);
});

test("a message with no usable id never reaches the daemon", async () => {
  let called = false;
  await openWith({
    listProposals: async () => [proposal()],
    acceptProposal: async () => {
      called = true;
      return { ok: true as const };
    },
  });
  await send({ type: "accept" });
  await send({ type: "accept", id: "not-a-number" });

  assert.equal(called, false);
});

// ---- the combined accept and the line on what landed ---------------------------

/** A node the accept answers, flagged in its own right unless told otherwise. */
function answered(over: Record<string, unknown> = {}): Record<string, unknown> {
  return { label: "HORIZON_AREA", status: "provisional", flagged: true, flag_source: "direct", ...over };
}

/** A proposal on a node flagged in its own right. */
function onFlaggedNode(over: Partial<NodeEditProposal> = {}): NodeEditProposal {
  return proposal({ subject_flag: "direct", subject_flag_reason: "factor of two", subject_flag_token: "shown-token", ...over });
}

interface Stub {
  log: string[];
  client: Record<string, unknown>;
}

/** A client whose list serves `entries` and whose accept answers `accept`;
 *  every write is logged in order. */
function stub(
  entries: NodeEditProposal[],
  accept: () => Promise<unknown>,
  unflag: (label: string, reason?: string) => Promise<unknown> = async () => ({ node: {} }),
): Stub {
  const log: string[] = [];
  return {
    log,
    client: {
      listProposals: async () => entries,
      acceptProposal: async (id: number, clear?: { flag_token?: string; reason?: string }) => {
        log.push(clear ? `accept-clear ${id} (${clear.flag_token}, ${clear.reason})` : `accept ${id}`);
        return accept();
      },
      unflagNode: async (label: string, reason?: string) => {
        log.push(`unflag ${label} (${reason ?? "no reason"})`);
        return unflag(label, reason);
      },
      rejectProposal: async (id: number) => {
        log.push(`reject ${id}`);
        return { ok: true };
      },
    },
  };
}

function lines(): unknown[] {
  return postsOfType("proposal-landed").map((m) => m.line);
}

test("Accept alone sends no clearing", async () => {
  const { log, client } = stub([onFlaggedNode()], async () => ({ ok: true, node: answered() }));
  await openWith(client);
  await send({ type: "accept", id: 3 });

  assert.deepEqual(log, ["accept 3"]);
  assert.deepEqual(lines(), ["Accepted the edit to «HORIZON_AREA» (content). The node is still flagged."]);
});

const cleared = {
  outcome: "cleared", flag_inherited_from: null, released: [], unflagged: [], reopened: [],
};

test("the combined accept submits one request with the displayed token and uses the receipt", async () => {
  const { log, client } = stub([onFlaggedNode()], async () => ({
    ok: true,
    node: answered({ label: "SCHWARZSCHILD_AREA" }),
    clear: { ...cleared, flag_inherited_from: "TIP" },
  }));
  await openWith(client);
  await send({ type: "accept-clear", id: 3, flag_token: "shown-token" });

  assert.deepEqual(log, ["accept-clear 3 (shown-token, factor of four)"]);
  assert.deepEqual(lines(), [
    "Accepted the edit to «SCHWARZSCHILD_AREA» (content). Its own flag is cleared. It still inherits a flag from «TIP».",
  ]);
  assert.equal(postsOfType("proposal-error").length, 0);
});

test("a refused and a thrown accept clear nothing, show the refusal by the buttons and give no line", async () => {
  const outcomes: Array<() => Promise<unknown>> = [
    async () => ({ ok: false, errors: [{ message: "the node is locked" }] }),
    async () => {
      throw new Error("the engine went away");
    },
  ];
  for (const accept of outcomes) {
    const { log, client } = stub([onFlaggedNode()], accept);
    await openWith(client);
    await send({ type: "accept-clear", id: 3, flag_token: "shown-token" });

    assert.deepEqual(log, ["accept-clear 3 (shown-token, factor of four)"]);
    assert.deepEqual(lines(), []);
    const last = recorded.posted.at(-1) as Record<string, unknown>;
    assert.equal(last.type, "proposal-error");
    assert.match(String(last.message), /locked|went away/);
  }
});

test("a refused combined clear leaves the proposal pending and gives no landed line", async () => {
  const { log, client } = stub([onFlaggedNode()], async () => ({
    ok: false, errors: [{ message: "The flag has changed." }],
  }));
  await openWith(client);
  await send({ type: "accept-clear", id: 3, flag_token: "shown-token" });
  assert.deepEqual(log, ["accept-clear 3 (shown-token, factor of four)"]);
  assert.deepEqual(lines(), []);
  assert.equal(postsOfType("proposal-error").at(-1)?.message, "The flag has changed.");
});

test("the line names only the fields the card shows as changed, in the card's order, as the rail names them", async () => {
  const entry = onFlaggedNode({
    subject_flag: null,
    subject_flag_reason: null,
    proposed: { assumptions: ["b", "a"], variables_introduced: ["x", "y"], content: "same", description: "new" },
    current: { assumptions: ["a", "b"], variables_introduced: ["x"], content: "same", description: "old" },
  });
  const { client } = stub([entry], async () => ({ ok: true, node: answered({ flagged: false, flag_source: null }) }));
  await openWith(client);
  await send({ type: "accept", id: 3 });
  assert.deepEqual(lines(), ["Accepted the edit to «HORIZON_AREA» (description, variables introduced)."]);

  // A list reordered and nothing else, and a text proposed equal to its value:
  // the card shows no field as changed, and the line names none.
  const unchanged = onFlaggedNode({
    subject_flag: null,
    subject_flag_reason: null,
    proposed: { assumptions: ["b", "a"], content: "same" },
    current: { assumptions: ["a", "b"], content: "same" },
  });
  const second = stub([unchanged], async () => ({ ok: true, node: answered({ flagged: false, flag_source: null }) }));
  await openWith(second.client);
  await send({ type: "accept", id: 3 });
  assert.deepEqual(lines(), ["Accepted the edit to «HORIZON_AREA»."]);
});

test("a node the card showed unflagged that the accept put under a flagged dependency is now flagged", async () => {
  const entry = proposal({
    subject_flag: null,
    subject_flag_reason: null,
    proposed: { dependencies: ["FLAGGED_LEMMA"] },
    current: { dependencies: [] },
  });
  const { client } = stub([entry], async () => ({ ok: true, node: answered({ flag_source: "inherited" }) }));
  await openWith(client);
  await send({ type: "accept", id: 3 });

  assert.deepEqual(lines(), ["Accepted the edit to «HORIZON_AREA» (dependencies). The node is now flagged."]);
});

test("the line says nothing of a flag for a flagged prenode row, an entry without the key, or an entry no longer held", async () => {
  const prenode = proposal({
    subject_kind: "prenode",
    subject: "draft:HUSK",
    subject_label_snapshot: "draft:HUSK",
    subject_flag: null,
    subject_flag_reason: null,
  });
  const cases: Array<[NodeEditProposal[], Record<string, unknown>, string]> = [
    [[prenode], answered({ label: "draft:HUSK", status: "prenode" }), "Accepted the edit to «draft:HUSK» (content)."],
    // An older engine serves no subject_flag at all.
    [[proposal()], answered(), "Accepted the edit to «HORIZON_AREA» (content)."],
    // The list the host holds no longer has the pressed proposal.
    [[], answered(), "Accepted the edit to «HORIZON_AREA»."],
  ];
  for (const [entries, node, line] of cases) {
    const { client } = stub(entries, async () => ({ ok: true, node }));
    await openWith(client);
    await send({ type: "accept", id: 3 });
    assert.deepEqual(lines(), [line]);
  }
});

test("the whole line comes from an accept whose own write refreshed the list before it answered", async () => {
  let entries: NodeEditProposal[] = [onFlaggedNode()];
  let panel: ProposalPanel | undefined;
  const log: string[] = [];
  panel = await openWith({
    listProposals: async () => entries,
    acceptProposal: async (id: number, clear: { flag_token?: string; reason?: string }) => {
      log.push(`accept-clear ${id} (${clear.flag_token}, ${clear.reason})`);
      // The accept's own node write: the queue is read again, without it.
      entries = [];
      await panel!.refresh();
      return { ok: true, node: answered(), clear: cleared };
    },
  });
  await send({ type: "accept-clear", id: 3, flag_token: "shown-token" });

  assert.deepEqual(log, ["accept-clear 3 (shown-token, factor of four)"]);
  assert.deepEqual(lines(), ["Accepted the edit to «HORIZON_AREA» (content). Its own flag is cleared."]);
});

test("the line is posted after the refresh, and a rejection posts none", async () => {
  const { client } = stub([onFlaggedNode()], async () => ({ ok: true, node: answered() }));
  await openWith(client);
  await send({ type: "accept", id: 3 });
  const types = recorded.posted.map((m) => (m as { type?: string }).type);
  assert.equal(types.at(-1), "proposal-landed");
  assert.equal(types.at(-2), "proposals");

  const second = stub([onFlaggedNode()], async () => ({ ok: true }));
  await openWith(second.client);
  responses.showInputBox.push("not needed");
  await send({ type: "reject", id: 3 });
  assert.deepEqual(second.log, ["reject 3"]);
  assert.deepEqual(lines(), []);
});

// ---- every press answered, mounted ----------------------------------------------

/** Open the panel against a provider the test can switch, mount its own page
 *  under JSDOM, and carry messages both ways, so a press is answered as the
 *  page would see it. */
async function mountPanel(provider: () => Promise<unknown>) {
  resetVscodeMock();
  const panel = new ProposalPanel(
    { extensionUri: vscode.Uri.file("/ext") } as unknown as vscode.ExtensionContext,
    provider as never,
    () => undefined,
  );
  await panel.open();
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  const dom = new JSDOM(String(recorded.webviewPanels.at(-1)!.webview.html), { runScripts: "outside-only" });
  const fromPage: Array<Record<string, unknown>> = [];
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: (m: unknown) => fromPage.push({ ...(m as Record<string, unknown>) }),
  });
  installSmartFieldRuntime(dom);
  installKatexStub(dom);
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent && script.textContent.trim()) {
      dom.window.eval(script.textContent);
    }
  }
  let delivered = 0;
  const flush = () => {
    for (const message of recorded.posted.slice(delivered)) {
      dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data: message }));
    }
    delivered = recorded.posted.length;
  };
  flush();
  const doc = dom.window.document;
  const disabled = (id = 3) =>
    [...doc.querySelectorAll<HTMLButtonElement>(`[data-proposal="${id}"] [data-proposal-act]`)].map((b) => b.disabled);
  /** Press a button of card 3; answers what the card's buttons were at the
   *  press, and after the host answered it. */
  const press = async (act: string) => {
    fromPage.length = 0;
    doc.querySelector<HTMLButtonElement>(`[data-proposal="3"] [data-proposal-act="${act}"]`)!.click();
    const atPress = disabled();
    for (const message of fromPage.splice(0)) {
      await recorded.webviewPanels.at(-1)!.__receive(message);
    }
    flush();
    return { atPress, after: disabled() };
  };
  return { panel, doc, press, disabled, close: () => dom.window.close() };
}

test("a press the host cannot send is refused by the buttons in that press's words, and the card comes live", async () => {
  for (const [act, words] of [
    ["accept", "Could not accept the proposal."],
    ["accept-clear", "Could not accept the proposal."],
    ["reject", "Could not reject the proposal."],
  ]) {
    let connected = true;
    const { client } = stub([onFlaggedNode()], async () => ({ ok: true }));
    const { doc, press, close } = await mountPanel(async () => (connected ? client : undefined));
    try {
      connected = false;
      const { atPress, after } = await press(act);
      assert.deepEqual(atPress, [true, true, true], act);
      assert.deepEqual(after, [false, false, false], act);
      assert.equal(doc.querySelector('[data-proposal-error="3"]')!.textContent, words);
      assert.equal((recorded.posted.at(-1) as Record<string, unknown>).type, "proposal-error");
    } finally {
      close();
    }
  }
});

test("a rejection whose reason box is dismissed is answered with the list, and the card comes live", async () => {
  const { log, client } = stub([onFlaggedNode()], async () => ({ ok: true }));
  const { press, close } = await mountPanel(async () => client);
  try {
    const { atPress, after } = await press("reject");
    assert.deepEqual(atPress, [true, true, true]);
    assert.deepEqual(after, [false, false, false]);
    assert.deepEqual(log, []);
    assert.equal((recorded.posted.at(-1) as Record<string, unknown>).type, "proposals");
  } finally {
    close();
  }
});

test("a refused press on a stale card leaves its accepting buttons disabled and Reject live", async () => {
  const { client } = stub([onFlaggedNode({ stale: true })], async () => ({ ok: true }));
  client.rejectProposal = async () => ({ ok: false, errors: [{ message: "refused" }] });
  const { press, close } = await mountPanel(async () => client);
  try {
    responses.showInputBox.push("moved");
    const { atPress, after } = await press("reject");
    assert.deepEqual(atPress, [true, true, true]);
    assert.deepEqual(after, [true, true, false]);
  } finally {
    close();
  }
});

test("an accept, or a rejection, whose list cannot be read again is answered with the list held, less the settled proposal", async () => {
  for (const act of ["accept", "reject"]) {
    let readable = true;
    const { client } = stub([onFlaggedNode(), onFlaggedNode({ id: 4 })], async () => ({ ok: true, node: answered() }));
    const list = client.listProposals as () => Promise<NodeEditProposal[]>;
    client.listProposals = async () => {
      if (!readable) {
        throw new Error("the engine went away");
      }
      return list();
    };
    const { doc, press, disabled, close } = await mountPanel(async () => client);
    try {
      readable = false;
      if (act === "reject") {
        responses.showInputBox.push("");
      }
      const { atPress, after } = await press(act);
      assert.deepEqual(atPress, [true, true, true], act);
      assert.deepEqual(after, [], `${act}: the settled card is not drawn again`);
      assert.deepEqual(disabled(4), [false, false, false], act);
      const held = postsOfType("proposals").at(-1)!.proposals as Array<Record<string, unknown>>;
      assert.deepEqual(held.map((card) => card.id), [4], act);
      if (act === "accept") {
        assert.equal(
          doc.querySelector('[role="status"]')!.textContent,
          "Accepted the edit to «HORIZON_AREA» (content). The node is still flagged.",
        );
      }
    } finally {
      close();
    }
  }
});

// ---- the flag's sentence, the clearing's outcome, and the fallback words --------

test("an accept on a node the card showed under an inherited flag says the node is still flagged", async () => {
  // The accept makes such a node a tip of its own.
  const entry = proposal({ subject_flag: "inherited", subject_flag_reason: null });
  const { log, client } = stub([entry], async () => ({ ok: true, node: answered() }));
  await openWith(client);
  await send({ type: "accept", id: 3 });

  assert.deepEqual(log, ["accept 3"]);
  assert.deepEqual(lines(), ["Accepted the edit to «HORIZON_AREA» (content). The node is still flagged."]);
});

test("a plain accept whose answer carries no node says nothing of a flag, though the card showed one", async () => {
  const { log, client } = stub([onFlaggedNode()], async () => ({ ok: true }));
  await openWith(client);
  await send({ type: "accept", id: 3 });

  assert.deepEqual(log, ["accept 3"]);
  assert.deepEqual(lines(), ["Accepted the edit to «HORIZON_AREA» (content)."]);
});

test("a combined accept without a displayed token makes no request and shows the refusal", async () => {
  const { log, client } = stub([onFlaggedNode()], async () => ({ ok: true }));
  await openWith(client);
  await send({ type: "accept-clear", id: 3 });

  assert.deepEqual(log, []);
  assert.deepEqual(lines(), []);
  assert.equal(postsOfType("proposal-error").at(-1)?.message, "Could not accept the proposal.");
});

test("a delayed press sends its rendered token even after the host refreshed the card", async () => {
  const { log, client } = stub([onFlaggedNode({ subject_flag_token: "replacement" })], async () => ({
    ok: false, errors: [{ message: "The flag has changed." }],
  }));
  await openWith(client);
  await send({ type: "accept-clear", id: 3, flag_token: "shown-token" });
  assert.deepEqual(log, ["accept-clear 3 (shown-token, factor of four)"]);
  assert.deepEqual(lines(), []);
});

test("a refusal that carries no message is shown in the words for that kind of press", async () => {
  const cases: Array<[string, Record<string, unknown>, string]> = [
    ["accept", { ok: false }, "Could not accept the proposal."],
    ["accept", { ok: false, errors: [] }, "Could not accept the proposal."],
    ["accept-clear", { ok: false }, "Could not accept the proposal."],
    ["reject", { ok: false }, "Could not reject the proposal."],
    ["reject", { ok: false, errors: [] }, "Could not reject the proposal."],
  ];
  for (const [act, refusal, words] of cases) {
    const { client } = stub([onFlaggedNode()], async () => refusal);
    client.rejectProposal = async () => refusal;
    await openWith(client);
    if (act === "reject") {
      responses.showInputBox.push("");
    }
    await send({ type: act, id: 3, flag_token: "shown-token" });

    const last = recorded.posted.at(-1) as Record<string, unknown>;
    assert.deepEqual([last.type, last.id, last.message], ["proposal-error", 3, words], `${act} ${JSON.stringify(refusal)}`);
  }
});

test("a refused and a thrown accept read the list again before the refusal is posted", async () => {
  const outcomes: Array<() => Promise<unknown>> = [
    async () => ({ ok: false, errors: [{ message: "the node is locked" }] }),
    async () => {
      throw new Error("the engine went away");
    },
  ];
  for (const accept of outcomes) {
    const log: Array<{ op: string; posted: number }> = [];
    await openWith({
      listProposals: async () => {
        log.push({ op: "list", posted: recorded.posted.length });
        return [onFlaggedNode()];
      },
      acceptProposal: async () => {
        log.push({ op: "accept", posted: recorded.posted.length });
        return accept();
      },
    });
    await send({ type: "accept", id: 3 });

    const refusalAt = recorded.posted.findIndex((m) => (m as { type?: string }).type === "proposal-error");
    assert.ok(refusalAt >= 0, "the refusal was posted");
    const acceptAt = log.findIndex((call) => call.op === "accept");
    const reread = log.slice(acceptAt + 1).find((call) => call.op === "list");
    assert.ok(reread, "the list was read again after the accept");
    assert.ok(reread.posted <= refusalAt, "the list was read again before the refusal was posted");
  }
});

// ---- a client provider that throws ----------------------------------------------

test("a press whose client provider throws is refused by the buttons in that press's words, and the card comes live", async () => {
  for (const [act, words] of [
    ["accept", "Could not accept the proposal."],
    ["accept-clear", "Could not accept the proposal."],
    ["reject", "Could not reject the proposal."],
  ]) {
    let broken = false;
    const { log, client } = stub([onFlaggedNode()], async () => ({ ok: true }));
    const { doc, press, close } = await mountPanel(async () => {
      if (broken) {
        throw new Error("the engine could not be started");
      }
      return client;
    });
    try {
      broken = true;
      const { atPress, after } = await press(act);
      assert.deepEqual(atPress, [true, true, true], act);
      assert.deepEqual(after, [false, false, false], act);
      assert.equal(doc.querySelector('[data-proposal-error="3"]')!.textContent, words, act);
      assert.deepEqual(log, [], act);
    } finally {
      close();
    }
  }
});

test("an accept that landed before the client provider threw at the refresh posts the held list without its card, and the line", async () => {
  for (const act of ["accept", "accept-clear"]) {
    let broken = false;
    const { log, client } = stub([onFlaggedNode(), onFlaggedNode({ id: 4 })], async () => {
      // The edit lands; the engine is lost before the list is read again.
      broken = true;
      return { ok: true, node: answered(), clear: act === "accept-clear" ? cleared : undefined };
    });
    const { doc, press, disabled, close } = await mountPanel(async () => {
      if (broken) {
        throw new Error("the engine could not be started");
      }
      return client;
    });
    try {
      const { atPress, after } = await press(act);
      assert.deepEqual(atPress, [true, true, true], act);
      assert.deepEqual(after, [], `${act}: the accepted card is not drawn again`);
      assert.deepEqual(disabled(4), [false, false, false], act);
      const held = postsOfType("proposals").at(-1)!.proposals as Array<Record<string, unknown>>;
      assert.deepEqual(held.map((card) => card.id), [4], act);
      assert.equal(
        doc.querySelector('[role="status"]')!.textContent,
        act === "accept"
          ? "Accepted the edit to «HORIZON_AREA» (content). The node is still flagged."
          : "Accepted the edit to «HORIZON_AREA» (content). Its own flag is cleared.",
      );
      assert.deepEqual(log, act === "accept" ? ["accept 3"] : ["accept-clear 3 (shown-token, factor of four)"]);
    } finally {
      close();
    }
  }
});

test("a dismissed reason box whose refresh finds no engine is answered with the list held", async () => {
  let calls = 0;
  let armed = false;
  const { log, client } = stub([onFlaggedNode()], async () => ({ ok: true }));
  // Armed, the provider answers the press and has no engine at the refresh.
  const { press, close } = await mountPanel(async () => (armed && ++calls > 1 ? undefined : client));
  try {
    armed = true;
    const { atPress, after } = await press("reject");
    assert.deepEqual(atPress, [true, true, true]);
    assert.deepEqual(after, [false, false, false]);
    assert.equal(calls, 2, "the press and its refresh each asked for the engine");
    assert.deepEqual(log, []);
    const last = recorded.posted.at(-1) as Record<string, unknown>;
    assert.equal(last.type, "proposals");
    assert.deepEqual((last.proposals as Array<Record<string, unknown>>).map((card) => card.id), [3]);
  } finally {
    close();
  }
});

// ---- the list's reads, in order -------------------------------------------------

/** A list read the test answers by hand, one deferred answer per call, once
 *  the panel has opened on a first list. */
function deferredListReads() {
  const pending: Array<{ resolve: (rows: NodeEditProposal[]) => void; reject: (error: Error) => void }> = [];
  let immediate: NodeEditProposal[] | null = [proposal()];
  return {
    pending,
    stopAnsweringAtOnce: () => {
      immediate = null;
    },
    listProposals: () => {
      if (immediate) {
        return Promise.resolve(immediate);
      }
      return new Promise<NodeEditProposal[]>((resolve, reject) => pending.push({ resolve, reject }));
    },
  };
}

function settle(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

function lastListIds(): unknown[] {
  return (postsOfType("proposals").at(-1)!.proposals as Array<Record<string, unknown>>).map((card) => card.id);
}

test("an earlier list read answering after a later one was applied changes nothing", async () => {
  const reads = deferredListReads();
  const panel = await openWith({ listProposals: reads.listProposals });
  reads.stopAnsweringAtOnce();

  const earlierDone = panel.refresh();
  const laterDone = panel.refresh();
  await settle();
  assert.equal(reads.pending.length, 2, "two reads are under way");
  const [earlier, later] = reads.pending;

  later.resolve([]);
  await laterDone;
  assert.deepEqual(lastListIds(), []);
  const posts = recorded.posted.length;
  earlier.resolve([proposal()]);
  await earlierDone;
  assert.equal(recorded.posted.length, posts, "the earlier answer is not posted");

  // Nor is it held: a refresh that cannot read the list posts the later one.
  const failing = panel.refresh();
  await settle();
  reads.pending[2].reject(new Error("the engine went away"));
  await failing;
  assert.deepEqual(lastListIds(), [], "the earlier answer is not held");
});

test("an earlier list read answering first is applied, and stands where the later read fails", async () => {
  const reads = deferredListReads();
  const panel = await openWith({ listProposals: reads.listProposals });
  reads.stopAnsweringAtOnce();

  const earlierDone = panel.refresh();
  const laterDone = panel.refresh();
  await settle();
  const [earlier, later] = reads.pending;

  earlier.resolve([proposal({ id: 5 })]);
  await earlierDone;
  assert.deepEqual(lastListIds(), [5]);
  later.reject(new Error("the engine went away"));
  await laterDone;
  assert.deepEqual(lastListIds(), [5], "the failed read leaves the earlier answer");
});

test("an earlier list read answering first is applied, then replaced by the later one", async () => {
  const reads = deferredListReads();
  const panel = await openWith({ listProposals: reads.listProposals });
  reads.stopAnsweringAtOnce();

  const earlierDone = panel.refresh();
  const laterDone = panel.refresh();
  await settle();
  const [earlier, later] = reads.pending;

  earlier.resolve([proposal({ id: 5 })]);
  await earlierDone;
  assert.deepEqual(lastListIds(), [5]);
  later.resolve([proposal({ id: 6 })]);
  await laterDone;
  assert.deepEqual(lastListIds(), [6]);
});

test("a refused or thrown press whose list cannot be read again keeps its card in the list held, live under the refusal", async () => {
  const failures: Array<[string, () => Promise<unknown>, string]> = [
    ["reject", async () => ({ ok: false, errors: [{ message: "the proposal is gone" }] }), "the proposal is gone"],
    [
      "reject",
      async () => {
        throw new Error("socket hang up");
      },
      "socket hang up",
    ],
    ["accept", async () => ({ ok: false, errors: [{ message: "the node is locked" }] }), "the node is locked"],
    [
      "accept",
      async () => {
        throw new Error("socket hang up");
      },
      "socket hang up",
    ],
  ];
  for (const [act, outcome, message] of failures) {
    let readable = true;
    const { client } = stub([onFlaggedNode()], outcome);
    client.rejectProposal = outcome;
    const list = client.listProposals as () => Promise<NodeEditProposal[]>;
    client.listProposals = async () => {
      if (!readable) {
        throw new Error("the engine went away");
      }
      return list();
    };
    const { doc, press, close } = await mountPanel(async () => client);
    try {
      readable = false;
      if (act === "reject") {
        responses.showInputBox.push("");
      }
      const { atPress, after } = await press(act);
      const name = `${act}: ${message}`;
      assert.deepEqual(atPress, [true, true, true], name);
      assert.deepEqual(after, [false, false, false], name);
      const held = postsOfType("proposals").at(-1)!.proposals as Array<Record<string, unknown>>;
      assert.deepEqual(held.map((card) => card.id), [3], name);
      assert.equal(doc.querySelector('[data-proposal-error="3"]')!.textContent, message, name);
      assert.deepEqual(lines(), [], name);
    } finally {
      close();
    }
  }
});
