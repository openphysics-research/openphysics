// Install the vscode runtime double before loading the panel under test.
import { recorded, resetVscodeMock } from "./vscodeMock";
import { AuditPanel } from "../panels/auditPanel";

import { strict as assert } from "node:assert";
import { test } from "node:test";
import { JSDOM } from "jsdom";
import * as vscode from "vscode";
import { installKatexStub, mathSources } from "./katexStub";
import { installSmartFieldRuntime } from "./smartFieldRuntime";
import type { BackendClient } from "../backendClient";
import type { ChangeGroup, ChangeRow, ChangesResponse } from "../types";

function change(overrides: Partial<ChangeRow> & { change_id: number }): ChangeRow {
  return {
    node_id: 1,
    session_id: "session-a",
    turn_id: null,
    node_label_snapshot: "a-node",
    target_kind: "node",
    target_id: null,
    target_label_snapshot: null,
    operation: "create",
    actor: "agent",
    field: null,
    old_value: null,
    new_value: null,
    reason: null,
    created_at: "2026-08-04T09:00:00Z",
    attribution_status: "certain",
    ...overrides,
  };
}

function group(label: string, changeIds: number[]): ChangeGroup {
  return { key: label, label, count: changeIds.length, change_ids: changeIds };
}

/** Mount the audit panel's own HTML and run its inline script against it, then
 *  hand it the payload the host just posted — the markup and the runtime that
 *  binds it are exercised as a pair, over a real projected response. */
async function mountAudit(response: ChangesResponse, groupBy = "session") {
  resetVscodeMock();
  const requests: unknown[] = [];
  const client = {
    changes: async (request: unknown) => {
      requests.push(request);
      return response;
    },
  };
  const panel = new AuditPanel(
    { extensionUri: vscode.Uri.file("/ext") } as unknown as vscode.ExtensionContext,
    async () => client as unknown as BackendClient,
    async () => undefined,
    () => undefined,
  );
  await panel.open();
  // Posts queue behind the webview's ready handshake; open the pipe first.
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  if (groupBy) {
    await recorded.webviewPanels.at(-1)!.__receive({ type: "set-group", groupBy });
  }

  const html = String(recorded.webviewPanels.at(-1)!.webview.html);
  const dom = new JSDOM(html, { runScripts: "outside-only" });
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
  const audit = recorded.posted.filter(
    (value): value is Record<string, unknown> => (value as { type?: string })?.type === "audit",
  );
  dom.window.dispatchEvent(
    new dom.window.MessageEvent("message", { data: audit.at(-1) }),
  );
  return {
    panel,
    doc: dom.window.document,
    requests,
    posted,
    close: () => dom.window.close(),
  };
}

/** The header's shown-count, and every group's printed count, as rendered. */
function counts(doc: Document): { header: number; total: number; groups: number[] } {
  const header = Number(/^(\d+) \//.exec(doc.getElementById("count")!.textContent!)![1]);
  const total = Number(/\/ (\d+) events$/.exec(doc.getElementById("count")!.textContent!)![1]);
  const groups = [...doc.querySelectorAll(".group-head .muted")].map((el) =>
    Number(el.textContent!.replace("· ", "")),
  );
  return { header, total, groups };
}

function sum(values: number[]): number {
  return values.reduce((total, value) => total + value, 0);
}

test("the grouped audit header counts exactly the rows the groups print", async () => {
  const { doc, close } = await mountAudit({
    changes: [
      change({ change_id: 1, session_id: "session-a" }),
      change({ change_id: 2, session_id: "session-a" }),
      change({ change_id: 3, session_id: "session-b" }),
    ],
    groups: [group("session-a", [1, 2]), group("session-b", [3])],
  });

  const { header, total, groups } = counts(doc);
  assert.deepEqual(groups, [2, 1], "each group prints the rows beneath it");
  assert.equal(header, sum(groups), "the header is the sum of the group counts");
  assert.equal(total, 3);
  assert.equal(doc.querySelectorAll(".ev").length, 3);
  close();
});

test("a filter shrinks a group's count and the header with it", async () => {
  const { doc, close } = await mountAudit({
    changes: [
      change({ change_id: 1, session_id: "session-a", actor: "agent" }),
      change({ change_id: 2, session_id: "session-a", actor: "human" }),
      change({ change_id: 3, session_id: "session-b", actor: "human" }),
    ],
    groups: [group("session-a", [1, 2]), group("session-b", [3])],
  });
  assert.deepEqual(counts(doc).groups, [2, 1], "unfiltered, both groups are whole");

  // Hide every human row: session-a loses one of two, session-b loses its only.
  (doc.querySelector('[data-actor="human"]') as HTMLElement).click();

  const { header, total, groups } = counts(doc);
  assert.deepEqual(groups, [1], "the filtered group prints its surviving row only");
  assert.equal(header, sum(groups), "the header still equals the sum of the group counts");
  assert.equal(header, 1);
  assert.equal(total, 3, "the total stays the whole window");
  close();
});

test("a group id with no row behind it drops silently, and is not counted", async () => {
  const { doc, close } = await mountAudit({
    changes: [change({ change_id: 1, session_id: "session-a" })],
    // 99 is a cascade-collapsed id: the group still names it, no row carries it.
    groups: [group("session-a", [1, 99])],
  });

  const { header, groups } = counts(doc);
  assert.deepEqual(groups, [1], "the group counts the row it could resolve");
  assert.equal(header, sum(groups));
  assert.equal(doc.querySelectorAll(".ev").length, 1, "no placeholder row appears");
  close();
});

test("a group left empty by the filters is not rendered at all", async () => {
  const { doc, close } = await mountAudit({
    changes: [
      change({ change_id: 1, session_id: "session-a", actor: "agent" }),
      change({ change_id: 2, session_id: "session-b", actor: "human" }),
    ],
    groups: [group("session-a", [1]), group("session-b", [2])],
  });
  assert.equal(doc.querySelectorAll(".group-head").length, 2);

  (doc.querySelector('[data-actor="human"]') as HTMLElement).click();

  const heads = [...doc.querySelectorAll(".group-head")];
  assert.equal(heads.length, 1, "the emptied group is gone, not printed as zero");
  assert.match(heads[0].textContent!, /^session-a/);
  assert.equal(counts(doc).header, 1);
  close();
});

test("groups emptied to nothing read as an empty window, not as a stale count", async () => {
  const { doc, close } = await mountAudit({
    changes: [change({ change_id: 1, session_id: "session-a", actor: "human" })],
    groups: [group("session-a", [1])],
  });

  (doc.querySelector('[data-actor="human"]') as HTMLElement).click();

  assert.equal(counts(doc).header, 0, "the header agrees that nothing is shown");
  assert.equal(doc.querySelectorAll(".group-head").length, 0);
  assert.match(doc.getElementById("feed")!.textContent!, /No activity in this window/);
  close();
});

test("a row no group claims is left out of the header it could not appear under", async () => {
  const { doc, close } = await mountAudit({
    changes: [
      change({ change_id: 1, session_id: "session-a" }),
      change({ change_id: 2, session_id: "session-a" }),
    ],
    // The groups cover only change 1: whatever the grouping did with change 2,
    // the header cannot claim a row the grouped feed never puts on screen.
    groups: [group("session-a", [1])],
  });

  const { header, total, groups } = counts(doc);
  assert.deepEqual(groups, [1]);
  assert.equal(header, sum(groups), "the header counts the rendered rows, not every filtered row");
  assert.equal(doc.querySelectorAll(".ev").length, 1);
  assert.equal(total, 2, "the window total still reports every row that arrived");
  close();
});

test("ungrouped, the header counts the filtered rows as before", async () => {
  const { doc, close } = await mountAudit(
    {
      changes: [
        change({ change_id: 1, actor: "agent" }),
        change({ change_id: 2, actor: "human" }),
      ],
    },
    "",
  );

  assert.deepEqual(counts(doc), { header: 2, total: 2, groups: [] });
  (doc.querySelector('[data-actor="human"]') as HTMLElement).click();
  assert.deepEqual(counts(doc), { header: 1, total: 2, groups: [] });
  close();
});

// ---- row text renders TeX ------------------------------------------------------

test("an audit row's text renders its math through the shared renderer", async () => {
  const { doc, close } = await mountAudit(
    {
      changes: [
        change({ change_id: 1, operation: "flag", new_value: "the mass term $E = mc^2$ is wrong" }),
      ],
    },
    "",
  );
  try {
    assert.deepEqual(mathSources(doc), ["E = mc^2"]);
    const row = doc.querySelector(".ev .s")!;
    assert.match(row.textContent!, /the mass term/);
  } finally {
    close();
  }
});

test("markup in an audit row's text stays literal", async () => {
  const { doc, close } = await mountAudit(
    { changes: [change({ change_id: 1, operation: "flag", new_value: "<b>not bold</b>" })] },
    "",
  );
  try {
    const row = doc.querySelector(".ev .s")!;
    assert.equal(row.querySelector("b"), null);
    assert.match(row.textContent!, /<b>not bold<\/b>/);
  } finally {
    close();
  }
});

test("an actor reads the same on the row as on its filter chip", async () => {
  const { doc, close } = await mountAudit({
    changes: [
      change({ change_id: 1, session_id: "session-a", actor: "human" }),
      change({ change_id: 2, session_id: "session-a", actor: "agent" }),
      change({ change_id: 3, session_id: "session-a", actor: "system" }),
    ],
    groups: [group("session-a", [1, 2, 3])],
  });

  const rows = [...doc.querySelectorAll(".ev .a")] as HTMLElement[];
  const rendered = rows.map((el) => el.textContent!.trim());
  const chips = [...doc.querySelectorAll("[data-actor]")].map((el) => el.textContent!.trim());
  assert.deepEqual(rendered, ["user", "agent", "system"], "the human write reads 'user'");
  assert.deepEqual(rendered, chips, "one actor, one spelling on both surfaces");
  // The coarse enum stays on the class, which is what colours the row.
  assert.deepEqual(rows.map((el) => el.className), ["a human", "a agent", "a system"]);
  close();
});

test("the Judgments chip filters a node's judgment, and the Nodes chip leaves it shown", async () => {
  const { doc, close } = await mountAudit(
    {
      changes: [
        change({ change_id: 2, operation: "judge_node", field: "verdict", new_value: "WARNING", node_label_snapshot: "A", target_label_snapshot: "A" }),
        change({ change_id: 1, operation: "create", node_label_snapshot: "B", target_label_snapshot: "B" }),
      ],
    },
    "",
  );
  const shown = () => [...doc.querySelectorAll(".ev .s")].map((el) => el.textContent);
  try {
    assert.ok(doc.querySelector('[data-cat="judgments"]'), "the chip is drawn");
    assert.deepEqual(shown(), ["judged «A»: WARNING", "created «B»"]);

    (doc.querySelector('[data-cat="nodes"]') as HTMLElement).click();
    assert.deepEqual(shown(), ["judged «A»: WARNING"]);
    (doc.querySelector('[data-cat="nodes"]') as HTMLElement).click();

    (doc.querySelector('[data-cat="judgments"]') as HTMLElement).click();
    assert.deepEqual(shown(), ["created «B»"]);
  } finally {
    close();
  }
});
