import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import { JSDOM } from "jsdom";

import { createUncuratedList } from "../webview/graph/uncurated";
import type { GraphPayloadNode, TargetPayload } from "../webview/graph/scene";

function setup() {
  const dom = new JSDOM("<body><div id='toolbar'></div><button id='outside'>outside</button></body>", {
    pretendToBeVisual: true,
  });
  const globals = globalThis as Record<string, unknown>;
  const previous = new Map<string, unknown>();
  const assign = (key: string, value: unknown): void => {
    previous.set(key, globals[key]);
    Object.defineProperty(globals, key, { configurable: true, writable: true, value });
  };
  assign("window", dom.window);
  assign("document", dom.window.document);

  const toolbar = dom.window.document.getElementById("toolbar") as unknown as HTMLElement;
  const opened: string[] = [];
  const list = createUncuratedList(toolbar, { open: (handle) => opened.push(handle) });
  const restore = (): void => {
    list.destroy();
    for (const [key, value] of previous) {
      if (value === undefined) delete globals[key];
      else Object.defineProperty(globals, key, { configurable: true, writable: true, value });
    }
    dom.window.close();
  };
  return { dom, toolbar, list, opened, restore };
}

function prenode(
  label: string,
  extra: Partial<GraphPayloadNode> = {},
): GraphPayloadNode {
  return { label, status: "prenode", ...extra };
}

const TARGETS: TargetPayload[] = [
  { id: "goal-a", label: "GAUGE_GOAL", state: "active" },
  { id: "goal-b", label: "BOUNDARY_GOAL", state: "active" },
];

function rows(toolbar: HTMLElement): HTMLButtonElement[] {
  return [...toolbar.querySelectorAll<HTMLButtonElement>(".uncurated-list-row-button")];
}

describe("uncurated prenode list", () => {
  it("lists every open prenode in goal, missing-goal, and unplaced groups without a row cap", () => {
    const { toolbar, list, restore } = setup();
    try {
      const nodes = [
        prenode("DRAFT_A1", { draft_handle: "draft:a1", target_id: "goal-a", description: "First description." }),
        prenode("DRAFT_A2", { draft_handle: "draft:a2", target_id: "goal-a" }),
        prenode("DRAFT_A3", { draft_handle: "draft:a3", target_id: "goal-a" }),
        prenode("DRAFT_B1", { draft_handle: "draft:b1", target_id: "goal-b" }),
        prenode("DRAFT_B2", { draft_handle: "draft:b2", target_id: "goal-b" }),
        prenode("DRAFT_MISSING", { draft_handle: "draft:missing", target_id: "missing_goal" }),
        ...Array.from({ length: 5 }, (_, index) => prenode(`UNPLACED_${index}`, { draft_handle: `draft:unplaced-${index}` })),
        prenode("RESOLVED", { draft_resolution_state: "resolved" }),
        { label: "VERIFIED", status: "verified" },
      ];

      list.update(nodes, TARGETS);

      const toggle = toolbar.querySelector<HTMLButtonElement>(".uncurated-list-toggle")!;
      assert.equal(toggle.textContent, "Uncurated (11)");
      assert.equal(rows(toolbar).length, 11);
      assert.equal(toolbar.querySelector(".uncurated-list-count")?.textContent, "11 open prenodes");
      assert.equal(toolbar.querySelectorAll(".uncurated-list-group").length, 4);

      const groupNames = [...toolbar.querySelectorAll(".uncurated-list-group h3")].map((heading) => heading.textContent);
      assert.deepEqual(groupNames, ["Gauge goal", "Boundary goal", "Missing goal", "Unplaced"]);
      assert.ok(rows(toolbar).some((row) => row.getAttribute("aria-label")?.includes("draft:unplaced-4")));
      assert.equal(toolbar.querySelector(".uncurated-list-row-teaser")?.textContent, "First description.");
    } finally {
      restore();
    }
  });

  it("leaves the rows standing when a refresh repeats the nodes and targets", () => {
    const { toolbar, list, restore } = setup();
    try {
      const nodes = [prenode("DRAFT_A1", { draft_handle: "draft:a1", target_id: "goal-a" })];
      list.update(nodes, TARGETS);
      const before = rows(toolbar);
      assert.equal(before.length, 1);
      // The host re-sends freshly parsed copies on every refresh.
      list.update(nodes.map((item) => ({ ...item })), TARGETS.map((item) => ({ ...item })));
      assert.equal(rows(toolbar)[0], before[0]);

      list.update([...nodes, prenode("DRAFT_A2", { draft_handle: "draft:a2", target_id: "goal-a" })], TARGETS);
      assert.equal(rows(toolbar).length, 2);
      assert.notEqual(rows(toolbar)[0], before[0]);
    } finally {
      restore();
    }
  });

  it("takes an update again after it threw", () => {
    const { list, restore } = setup();
    try {
      const malformed = [prenode("DRAFT", { description: 5 as unknown as string })];
      assert.throws(() => list.update(malformed, []));
      assert.throws(() => list.update(malformed, []));
    } finally {
      restore();
    }
  });

  it("shows a quiet empty state and defaults absent resolution state to open", () => {
    const { toolbar, list, restore } = setup();
    try {
      list.update([], []);
      assert.equal(toolbar.querySelector(".uncurated-list-toggle")?.textContent, "Uncurated (0)");
      assert.equal(toolbar.querySelector(".uncurated-list-empty")?.textContent, "No open prenodes.");

      list.update([
        prenode("DEFAULT_OPEN"),
        prenode("CLOSED", { draft_resolution_state: "resolved" }),
      ], []);
      assert.equal(rows(toolbar).length, 1);
      assert.equal(rows(toolbar)[0].getAttribute("aria-label"), "Default open; record DEFAULT_OPEN; Open prenode");
    } finally {
      restore();
    }
  });

  it("opens and highlights a requested row without opening its content, then removes resolved rows on update", () => {
    const { toolbar, list, opened, restore } = setup();
    try {
      list.update([
        prenode("ONE", { draft_handle: "draft:one", target_id: "goal-a" }),
        prenode("TWO", { draft_handle: "draft:two", target_id: "goal-b" }),
      ], TARGETS);

      assert.equal(list.reveal("draft:two"), true);
      assert.equal(list.hasReveal(), true);
      assert.equal(list.isOpen(), true);
      const revealed = rows(toolbar).find((row) => row.getAttribute("aria-label")?.includes("draft:two"))!;
      assert.ok(revealed.classList.contains("is-revealed"));
      assert.equal(revealed.getAttribute("aria-current"), "true");
      assert.equal(revealed.dataset.draftHandle, "draft:two");
      assert.deepEqual(opened, []);
      assert.equal(list.reveal("missing"), false);

      list.update([
        prenode("ONE", { draft_handle: "draft:one", target_id: "goal-a" }),
        prenode("TWO", { draft_handle: "draft:two", target_id: "goal-b", draft_resolution_state: "resolved" }),
      ], TARGETS);
      assert.equal(rows(toolbar).length, 1);
      assert.equal(list.reveal("draft:two"), false);
      assert.equal(list.hasReveal(), false);
      assert.equal(toolbar.querySelector(".uncurated-list-toggle")?.textContent, "Uncurated (1)");
    } finally {
      restore();
    }
  });

  it("closes on Escape or outside click, restores focus on Escape, and opens the selected record", () => {
    const { dom, toolbar, list, opened, restore } = setup();
    try {
      list.update([prenode("NODE", { draft_handle: "draft:node", description: "<img src=x onerror=alert(1)>" })], []);
      const toggle = toolbar.querySelector<HTMLButtonElement>(".uncurated-list-toggle")!;
      const panel = toolbar.querySelector<HTMLElement>(".uncurated-list-panel")!;
      const outside = dom.window.document.getElementById("outside") as HTMLButtonElement;

      assert.equal(toolbar.querySelector("img"), null);
      assert.equal(toolbar.querySelector(".uncurated-list-row-teaser")?.textContent, "<img src=x onerror=alert(1)>");

      toggle.focus();
      toggle.click();
      assert.equal(list.isOpen(), true);
      assert.equal(panel.hidden, false);
      list.reveal("draft:node");
      const escape = new dom.window.KeyboardEvent("keydown", { bubbles: true, cancelable: true, key: "Escape" });
      dom.window.document.dispatchEvent(escape);
      assert.equal(escape.defaultPrevented, true);
      assert.equal(list.isOpen(), false);
      assert.equal(list.hasReveal(), false);
      assert.equal(toolbar.querySelector(".is-revealed"), null, "Escape consumes the list locator");
      assert.equal(dom.window.document.activeElement, toggle);

      toggle.click();
      assert.equal(toolbar.querySelector(".is-revealed"), null, "reopening does not restore a dismissed reference");
      list.reveal("draft:node");
      outside.dispatchEvent(new dom.window.MouseEvent("pointerdown", { bubbles: true }));
      assert.equal(list.isOpen(), false);
      assert.equal(list.hasReveal(), false);

      outside.addEventListener("click", () => list.reveal("draft:node"), { once: true });
      outside.dispatchEvent(new dom.window.MouseEvent("pointerdown", { bubbles: true }));
      outside.click();
      assert.equal(list.isOpen(), true, "a reveal during the later click must survive outside dismissal");

      rows(toolbar)[0].click();
      assert.deepEqual(opened, ["draft:node"]);
      assert.equal(list.isOpen(), false);
      assert.equal(list.hasReveal(), false);
      assert.equal(dom.window.document.activeElement, toggle);
    } finally {
      restore();
    }
  });
});
