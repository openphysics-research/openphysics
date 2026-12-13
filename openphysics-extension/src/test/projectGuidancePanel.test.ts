// Importing the vscode double first installs the `require("vscode")` hook
// before the panels (which import vscode) load below.
import { makeWebviewPanel, recorded, resetVscodeMock } from "./vscodeMock";
import {
  GUIDANCE_PANEL_TEXT,
  ProjectGuidancePanel,
  guidanceAudienceStyles,
} from "../panels/projectGuidancePanel";
import { WizardPanel } from "../panels/wizardPanel";
import { GUIDANCE_SAVE_TEXT } from "../guidanceSaves";

import { strict as assert } from "node:assert";
import * as fs from "node:fs";
import * as path from "node:path";
import { test } from "node:test";
import * as vscode from "vscode";
import { JSDOM } from "jsdom";
import { Engine, ROLES, named, row } from "./guidanceEngine";
import type { Call } from "./guidanceEngine";
import { installKatexStub } from "./katexStub";
import { installSmartFieldRuntime } from "./smartFieldRuntime";

// ---- the panel and its page ------------------------------------------------------

async function settle(): Promise<void> {
  for (let i = 0; i < 12; i += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

interface EntryView {
  id: string;
  labels: string[];
  audience: string[];
  noRole: string[];
  enabled: boolean | number;
  content: string;
  tags?: unknown;
}

interface State {
  entries: EntryView[];
  roles: Array<{ role_id: string; display_name: string }> | null;
  renderedPath: string;
  focusEntryId: string | null;
}

/** Open the panel over `engine`, mount its own page under JSDOM, and carry
 *  messages both ways. */
async function mount(
  engine: Engine,
  options: { shellRefresh?: () => Promise<void>; focus?: string; provider?: () => Promise<unknown> } = {},
) {
  resetVscodeMock();
  const shellRefreshes: number[] = [];
  const panel = new ProjectGuidancePanel({
    context: { extensionUri: vscode.Uri.file("/ext") } as unknown as vscode.ExtensionContext,
    clientProvider: (options.provider ?? (async () => engine.client)) as never,
    snapshotProvider: () => ({}) as never,
    refresh: async () => {
      shellRefreshes.push(Date.now());
      await options.shellRefresh?.();
    },
    appendLine: () => undefined,
    getBackendUpdateAvailable: () => false,
    getBackendVersionState: () => undefined,
  });
  const opened = panel.open(options.focus);
  const view = recorded.webviewPanels.at(-1)!;
  await view.__receive({ type: "ready" });
  await settle();
  void opened.catch(() => undefined);
  const dom = new JSDOM(String(view.webview.html), { runScripts: "outside-only" });
  const fromPage: Array<Record<string, unknown>> = [];
  const win = dom.window as unknown as Record<string, unknown>;
  win.acquireVsCodeApi = () => ({
    postMessage: (m: unknown) => fromPage.push(JSON.parse(JSON.stringify(m))),
  });
  installSmartFieldRuntime(dom);
  installKatexStub(dom);
  const focusCalls: Array<{ target: string; preventScroll: boolean }> = [];
  let scrolls = 0;
  const proto = dom.window.HTMLElement.prototype as unknown as Record<string, unknown>;
  const focus = proto.focus as (this: HTMLElement, options?: FocusOptions) => void;
  proto.focus = function (this: HTMLElement, opts?: FocusOptions) {
    focusCalls.push({ target: this.outerHTML.slice(0, 80), preventScroll: Boolean(opts?.preventScroll) });
    return focus.call(this, opts);
  };
  proto.scrollIntoView = () => {
    scrolls += 1;
  };
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent && script.textContent.trim()) {
      dom.window.eval(script.textContent);
    }
  }
  let delivered = 0;
  /** Hand the page every message the host posted since the last flush. */
  const flush = (): void => {
    for (const message of recorded.posted.slice(delivered)) {
      dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data: message }));
    }
    delivered = recorded.posted.length;
  };
  flush();
  const doc = dom.window.document;
  const entryEl = (id: string) =>
    [...doc.querySelectorAll("#entries > [data-id]")].find((el) => el.getAttribute("data-id") === id) as HTMLElement | undefined;
  const boxes = (id: string) =>
    [...entryEl(id)!.querySelectorAll<HTMLInputElement>("[data-audience]")].map((box) => ({
      name: box.getAttribute("data-audience-name")!,
      label: (box.closest("label")!.textContent ?? "").trim(),
      checked: box.checked,
    }));
  const box = (id: string, name: string) =>
    [...entryEl(id)!.querySelectorAll<HTMLInputElement>("[data-audience]")].find(
      (b) => b.getAttribute("data-audience-name") === name,
    )!;
  /** Deliver the page's messages to the host, without waiting for the host's
   *  answer; then let it run as far as the engine lets it. */
  const forward = async (): Promise<void> => {
    for (const message of fromPage.splice(0)) {
      if (message.type !== "ready") {
        void view.__receive(message);
      }
    }
    await settle();
    flush();
  };
  /** Send the host a message as the page would, and let it run. */
  const send = async (message: Record<string, unknown>): Promise<void> => {
    void view.__receive(message);
    await settle();
    flush();
  };
  /** Tick or untick one box as the user would. */
  const click = async (id: string, name: string): Promise<void> => {
    const target = box(id, name);
    target.focus();
    target.click();
    await forward();
  };
  const states = (): State[] =>
    recorded.posted.filter((m) => (m as { type?: string }).type === "state") as unknown as State[];
  const entryIn = (state: State, id: string) => state.entries.find((e) => e.id === id);
  return {
    panel,
    doc,
    dom,
    view,
    fromPage,
    flush,
    forward,
    send,
    click,
    entryEl,
    boxes,
    box,
    states,
    entryIn,
    summary: (id: string) => (entryEl(id)!.querySelector("[data-fold-summary]")!.textContent ?? "").trim(),
    fold: (id: string) => entryEl(id)!.querySelector("[data-fold]") as HTMLDetailsElement,
    focusCalls,
    scrolls: () => scrolls,
    shellRefreshes,
    /** Answer a held call, and let the host and the page run. */
    answer: async (call: Call): Promise<void> => {
      call.answer();
      await settle();
      flush();
    },
    fail: async (call: Call, message: string): Promise<void> => {
      call.fail(message);
      await settle();
      flush();
    },
    refresh: async (): Promise<void> => {
      void panel.refresh().catch(() => undefined);
      await settle();
      flush();
    },
    close: () => dom.window.close(),
  };
}

type Mounted = Awaited<ReturnType<typeof mount>>;

const T = GUIDANCE_PANEL_TEXT;

// ---- the audience shown ----------------------------------------------------------

test("an entry's summary names its audience in the picker's order, a role by its display name", async () => {
  const engine = new Engine([
    row("none"),
    row("main", { tags: ["only-main"] }),
    row("two", { tags: ["only-reviewer", "only-writer"] }),
    row("all", { tags: ["only-reviewer", "only-main", "only-writer"] }),
    row("gone", { tags: ["Only-OldRole"] }),
  ]);
  const m = await mount(engine);
  assert.equal(m.summary("none"), "Audience: every agent");
  assert.equal(m.summary("main"), "Audience: main agents");
  assert.equal(m.summary("two"), "Audience: Writer, Reviewer");
  assert.equal(m.summary("all"), "Audience: main agents, Writer, Reviewer");
  assert.equal(m.summary("gone"), "Audience: only-oldrole (no such role)");
  assert.deepEqual(m.boxes("gone"), [
    { name: "main", label: "Main agents", checked: false },
    { name: "orchestrator", label: "Orchestrator", checked: false },
    { name: "assistant", label: "Assistant", checked: false },
    { name: "calculator", label: "Calculator", checked: false },
    { name: "writer", label: "Writer", checked: false },
    { name: "reviewer", label: "Reviewer", checked: false },
    { name: "oldrole", label: "only-oldrole (no such role)", checked: true },
  ]);
  assert.deepEqual(m.boxes("two").filter((b) => b.checked).map((b) => b.name), ["writer", "reviewer"]);
  assert.equal(
    (m.fold("none").querySelector(".guidance-audience-note")!.textContent ?? "").trim(),
    "With none ticked, the entry is for every agent.",
  );
  assert.equal(m.fold("none").open, false, "a fold is closed until opened");
  m.close();
});

test("with no role list read, a role's tag stands by itself and unmarked, beside the main agents' box", async () => {
  const engine = new Engine([row("a", { tags: ["only-writer", "only-oldrole"] })]);
  engine.roles = () => new Error("engine busy");
  const m = await mount(engine);
  assert.equal(m.summary("a"), "Audience: only-writer, only-oldrole");
  assert.deepEqual(m.boxes("a"), [
    { name: "main", label: "Main agents", checked: false },
    { name: "writer", label: "only-writer", checked: true },
    { name: "oldrole", label: "only-oldrole", checked: true },
  ]);
  assert.equal(m.states().at(-1)!.roles, null);
  m.close();
});

test("after one good role list, a failed or an empty one changes nothing", async () => {
  const engine = new Engine([row("a", { tags: ["only-oldrole"] })]);
  const m = await mount(engine);
  assert.equal(m.summary("a"), "Audience: only-oldrole (no such role)");
  engine.roles = (n) => (n === 2 ? new Error("engine busy") : []);
  await m.panel.reloadRoles();
  await m.panel.reloadRoles();
  await m.refresh();
  assert.equal(engine.of("roles").length, 3);
  assert.deepEqual(m.states().at(-1)!.roles!.map((r) => r.role_id), ROLES.map((r) => r.role_id));
  assert.equal(m.summary("a"), "Audience: only-oldrole (no such role)");
  m.close();
});

for (const [name, first] of [["a failed", new Error("engine busy")], ["an empty", []]] as const) {
  test(`${name} first role list is read again at the next refresh, the entries posted without waiting for it`, async () => {
    const engine = new Engine([row("a", { tags: ["only-writer"] })]);
    engine.roles = (n) => (n === 1 ? first : ROLES);
    const m = await mount(engine);
    assert.equal(m.summary("a"), "Audience: only-writer");
    engine.held.add("roles");
    await m.refresh();
    assert.equal(engine.of("roles").length, 2, "read again while none is held");
    assert.equal(m.states().at(-1)!.roles, null, "the entries were posted ahead of the role list");
    assert.equal(m.summary("a"), "Audience: only-writer");
    await m.answer(engine.next("roles"));
    assert.equal(m.summary("a"), "Audience: Writer", "the list that arrived after the entries is drawn");
    await m.refresh();
    assert.equal(engine.of("roles").length, 2, "no read at a refresh once a list is held");
    m.close();
  });
}

test("the role list is read at the opening, at a reload of the skill library, and at no other refresh", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  assert.equal(engine.of("roles").length, 1);
  await m.refresh();
  await m.refresh();
  assert.equal(engine.of("roles").length, 1);
  await m.panel.reloadRoles();
  assert.equal(engine.of("roles").length, 2);
  await m.refresh();
  assert.equal(engine.of("roles").length, 2);
  m.close();
});

test("the role list goes with every state posted", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  m.fold("a").open = true;
  await m.click("a", "writer");
  await m.send({ type: "toggle-enabled", id: "a", enabled: false });
  await m.send({ type: "add" });
  const states = m.states();
  assert.ok(states.length >= 4);
  for (const state of states) {
    assert.deepEqual(state.roles!.map((r) => r.role_id), ROLES.map((r) => r.role_id));
  }
  m.close();
});

test("an entry's other tags stand on a line of their own under its head, outside the fold", async () => {
  const engine = new Engine([row("a", { tags: ["conventions", "only-main", "notation"] }), row("b")]);
  const m = await mount(engine);
  const line = m.entryEl("a")!.querySelector("[data-labels]")!;
  assert.equal(line.textContent, "Tags: conventions, notation");
  assert.equal(line.closest("[data-fold]"), null);
  assert.ok(line.previousElementSibling!.classList.contains("entry-head"));
  assert.ok(line.nextElementSibling!.hasAttribute("data-fold"));
  assert.equal(m.entryEl("b")!.querySelector("[data-labels]"), null);
  m.close();
});

test("a role's display name and a tag are shown as text, and a tag holding markup reads back from its box as it was", async () => {
  const engine = new Engine([row("a", { tags: ["only-<i>x</i>", "<b>label</b>"] })]);
  engine.roles = () => [{ role_id: "writer", display_name: "<b>Writer</b>" }];
  const m = await mount(engine);
  m.fold("a").open = true;
  assert.equal(m.summary("a"), "Audience: only-<i>x</i> (no such role)");
  assert.equal(m.entryEl("a")!.querySelector("[data-labels]")!.textContent, "Tags: <b>label</b>");
  assert.equal(m.entryEl("a")!.querySelector("i, b"), null, "no markup was made of them");
  assert.deepEqual(m.boxes("a").map((b) => b.label), ["Main agents", "<b>Writer</b>", "only-<i>x</i> (no such role)"]);
  await m.click("a", "writer");
  const save = engine.of("save").at(-1)!;
  assert.deepEqual(save.body, { entries: [{ id: "a", audience: ["writer", "<i>x</i>"] }] });
  assert.deepEqual(engine.saved("a")!.tags, ["only-<i>x</i>", "<b>label</b>", "only-writer"]);
  m.close();
});

test("the empty list says entries are standing instructions the agents follow", async () => {
  const m = await mount(new Engine([]));
  assert.equal(
    (m.doc.getElementById("entries")!.textContent ?? "").trim(),
    "No guidance yet — entries here are standing instructions the agents follow.",
  );
  m.close();
});

// ---- a tick ----------------------------------------------------------------------

test("a tick posts the names ticked, comes back at once, and saves that entry's audience alone", async () => {
  const engine = new Engine([row("a", { tags: ["notation"] }), row("b", { tags: ["only-main"] })]);
  const m = await mount(engine);
  engine.held.add("save");
  m.fold("a").open = true;
  m.box("a", "reviewer").click();
  assert.deepEqual(m.fromPage.at(-1), { type: "set-audience", id: "a", names: ["reviewer"] });
  m.box("a", "main").click();
  assert.deepEqual(m.fromPage.at(-1), { type: "set-audience", id: "a", names: ["main", "reviewer"] });
  m.fromPage.splice(0, m.fromPage.length - 1);
  await m.forward();
  assert.deepEqual(m.entryIn(m.states().at(-1)!, "a")!.audience, ["main", "reviewer"], "the state came back before the save answered");
  assert.equal(m.summary("a"), "Audience: main agents, Reviewer");
  const save = engine.next("save");
  assert.equal(engine.of("save").length, 1, "one save");
  assert.deepEqual(save.body, { entries: [{ id: "a", audience: ["main", "reviewer"] }] }, "the other entry is not named");
  await m.answer(save);
  assert.deepEqual(engine.saved("a")!.tags, ["notation", "only-main", "only-reviewer"]);
  assert.deepEqual(engine.saved("b")!.tags, ["only-main"]);
  m.close();
});

test("the audience is saved in the picker's order whatever order it was ticked in", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  await m.send({ type: "set-audience", id: "a", names: ["reviewer", "main", "writer"] });
  assert.deepEqual(engine.saved("a")!.tags, ["only-main", "only-writer", "only-reviewer"]);
  m.close();
});

test("the last box of an entry without labels, unticked, saves an empty list", async () => {
  const engine = new Engine([row("a", { tags: ["only-writer"] })]);
  const m = await mount(engine);
  m.fold("a").open = true;
  await m.click("a", "writer");
  assert.deepEqual(engine.of("save").at(-1)!.body, { entries: [{ id: "a", audience: [] }] });
  assert.deepEqual(engine.saved("a")!.tags, []);
  assert.equal(m.summary("a"), "Audience: every agent");
  m.close();
});

test("a name that is no role stays until its own box is unticked", async () => {
  const engine = new Engine([row("a", { tags: ["only-oldrole"] })]);
  const m = await mount(engine);
  m.fold("a").open = true;
  await m.click("a", "writer");
  assert.deepEqual(engine.of("save").at(-1)!.body, { entries: [{ id: "a", audience: ["writer", "oldrole"] }] });
  assert.deepEqual(engine.saved("a")!.tags, ["only-oldrole", "only-writer"]);
  assert.equal(m.summary("a"), "Audience: Writer, only-oldrole (no such role)");
  await m.click("a", "oldrole");
  assert.deepEqual(engine.saved("a")!.tags, ["only-writer"]);
  assert.deepEqual(m.boxes("a").map((b) => b.name), ["main", "orchestrator", "assistant", "calculator", "writer", "reviewer"]);
  m.close();
});

test("a tick on a new entry without content sends nothing", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  m.fold(id).open = true;
  await m.click(id, "writer");
  assert.equal(engine.of("save").length, 0);
  assert.equal(m.summary(id), "Audience: Writer");
  m.close();
});

test("a tick on an entry the panel no longer holds is dropped", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  const before = m.states().length;
  await m.send({ type: "set-audience", id: "gone", names: ["writer"] });
  assert.equal(engine.of("save").length, 0);
  assert.equal(m.states().length, before);
  assert.deepEqual(recorded.showErrorMessage, [], "no failure was raised and swallowed");
  m.close();
});

test("a refresh that answers between a tick and its save keeps the tick", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  engine.held.add("save");
  m.fold("a").open = true;
  await m.click("a", "writer");
  await m.refresh();
  assert.deepEqual(m.entryIn(m.states().at(-1)!, "a")!.audience, ["writer"]);
  assert.equal(m.box("a", "writer").checked, true);
  await m.answer(engine.next("save"));
  assert.deepEqual(m.entryIn(m.states().at(-1)!, "a")!.audience, ["writer"]);
  m.close();
});

test("of two quick ticks the second stands from its own state on, the first save's answer clearing nothing of it", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  engine.held.add("save");
  m.fold("a").open = true;
  m.fold("b").open = true;
  await m.click("a", "writer");
  await m.click("a", "reviewer");
  const from = m.states().length - 1;
  assert.deepEqual(m.entryIn(m.states()[from], "a")!.audience, ["writer", "reviewer"]);
  await m.answer(engine.next("save"));
  assert.deepEqual(engine.saved("a")!.tags, ["only-writer"]);
  // A tick on another entry posts the state at once, after the first answer.
  await m.click("b", "main");
  while (engine.of("save").some((c) => !c.answered)) {
    await m.answer(engine.next("save"));
  }
  for (const state of m.states().slice(from)) {
    assert.deepEqual(m.entryIn(state, "a")!.audience, ["writer", "reviewer"]);
  }
  assert.deepEqual(engine.saved("a")!.tags, ["only-writer", "only-reviewer"]);
  assert.equal(m.box("a", "reviewer").checked, true);
  m.close();
});

for (const refusedFirst of [false, true]) {
  test(`a tick, an untick and a tick again leave the box ticked from the last tick on${refusedFirst ? ", the first save refused" : ""}`, async () => {
    const engine = new Engine([row("a")]);
    const m = await mount(engine);
    engine.held.add("save");
    m.fold("a").open = true;
    await m.click("a", "writer");
    await m.click("a", "writer");
    await m.click("a", "writer");
    const from = m.states().length - 1;
    if (refusedFirst) {
      await m.fail(engine.next("save"), "refused");
    } else {
      await m.answer(engine.next("save"));
    }
    await m.answer(engine.next("save"));
    await m.refresh();
    await m.answer(engine.next("save"));
    for (const state of m.states().slice(from)) {
      assert.deepEqual(m.entryIn(state, "a")!.audience, ["writer"]);
    }
    assert.equal(m.box("a", "writer").checked, true);
    assert.deepEqual(engine.saved("a")!.tags, ["only-writer"]);
    m.close();
  });
}

test("an entry deleted with a pending audience takes it along", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  engine.held.add("save");
  m.fold("a").open = true;
  await m.click("a", "writer");
  await m.send({ type: "delete", id: "a" });
  // The tick's save is stored, its answer held back behind the deletion's,
  // which is refused: the engine still holds the entry.
  await m.answer(engine.next("save"));
  await m.fail(engine.next("save"), "refused");
  // The read that follows the refusal brings the entry back as the engine
  // holds it; another writer then gives it another audience.
  engine.rows = engine.rows.map((r) => (r.id === "a" ? { ...r, tags: ["only-main"] } : r));
  await m.refresh();
  assert.deepEqual(m.entryIn(m.states().at(-1)!, "a")!.audience, ["main"], "the read's entry carries no pending audience");
  m.close();
});

test("a refused save drops the tick, reads the list again and shows it, shows the failure, and the next save names only its own entry", async () => {
  const engine = new Engine([row("a"), row("b")]);
  engine.refuse = (body) => (named(body, "a")?.audience?.includes("writer") ? "Entry a: 'writer' is no audience" : null);
  const m = await mount(engine);
  m.fold("a").open = true;
  const reads = engine.of("read").length;
  // Another writer changes the other entry: the read after the refusal shows it.
  engine.rows = engine.rows.map((r) => (r.id === "b" ? { ...r, content: "b changed elsewhere" } : r));
  await m.click("a", "writer");
  assert.equal(engine.of("read").length, reads + 1, "read again");
  assert.deepEqual(m.entryIn(m.states().at(-1)!, "a")!.audience, []);
  assert.equal(m.entryIn(m.states().at(-1)!, "b")!.content, "b changed elsewhere");
  assert.equal(m.box("a", "writer").checked, false, "the box drawn again as stored");
  assert.match(String(recorded.showErrorMessage.at(-1)![0]), /is no audience/);
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  assert.deepEqual(engine.of("save").at(-1)!.body, { entries: [{ id: "b", enabled: false }] });
  assert.equal(engine.saved("b")!.enabled, false);
  m.close();
});

test("a new entry's ticks go with its first save, past a save of another entry, a refused one and a refresh", async () => {
  const engine = new Engine([row("b"), row("c")]);
  engine.refuse = (body) => (named(body, "c")?.enabled === false ? "refused" : null);
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  m.fold(id).open = true;
  await m.click(id, "writer");
  await m.click(id, "main");
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  assert.equal(engine.saved("b")!.enabled, false);
  await m.send({ type: "toggle-enabled", id: "c", enabled: false });
  assert.equal(engine.saved("c")!.enabled, true, "the second save was refused");
  await m.refresh();
  assert.deepEqual(m.entryIn(m.states().at(-1)!, id)!.audience, ["main", "writer"]);
  for (const save of engine.of("save")) {
    assert.equal(named(save.body, id), undefined);
  }
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "Use SI units." });
  assert.deepEqual(engine.of("save").at(-1)!.body, {
    entries: [{ id, title: "", content: "Use SI units.", enabled: true, audience: ["main", "writer"] }],
  });
  assert.deepEqual(engine.saved(id)!.tags, ["only-main", "only-writer"]);
  m.close();
});

// ---- the order of saves and reads ------------------------------------------------

test("a save is sent only when the one before it has answered, another entry's too, and not after the shell's refresh", async () => {
  const engine = new Engine([row("a"), row("b")]);
  let releaseShell: () => void = () => undefined;
  const m = await mount(engine, { shellRefresh: () => new Promise((resolve) => { releaseShell = resolve; }) });
  engine.held.add("save");
  m.fold("a").open = true;
  await m.click("a", "writer");
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  assert.equal(engine.of("save").length, 1, "the second waits for the first");
  await m.answer(engine.next("save"));
  assert.equal(m.shellRefreshes.length, 1, "the shell's refresh after the first save is under way");
  assert.equal(engine.of("save").length, 2, "and the second was sent without waiting for it");
  await m.answer(engine.next("save"));
  releaseShell();
  await settle();
  assert.equal(engine.saved("b")!.enabled, false);
  assert.deepEqual(engine.saved("a")!.tags, ["only-writer"]);
  m.close();
});

test("a save asked behind a refused one still goes", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  engine.held.add("save");
  await m.send({ type: "toggle-enabled", id: "a", enabled: false });
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  await m.fail(engine.next("save"), "disk full");
  assert.equal(engine.of("save").length, 2);
  await m.answer(engine.next("save"));
  assert.equal(engine.saved("b")!.enabled, false);
  m.close();
});

test("a Delete, an Enabled click and an edit asked while a save is out are not undone by its answer", async () => {
  const engine = new Engine([row("a"), row("b"), row("c"), row("d")]);
  const m = await mount(engine);
  engine.held.add("save");
  m.fold("a").open = true;
  await m.click("a", "writer");
  const from = m.states().length;
  await m.send({ type: "delete", id: "c" });
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  await m.send({ type: "smartfield:save", fieldId: "guidance:d:content", value: "d edited" });
  while (engine.of("save").some((c) => !c.answered)) {
    await m.answer(engine.next("save"));
  }
  assert.deepEqual(engine.rows.map((r) => r.id), ["a", "b", "d"]);
  assert.equal(engine.saved("b")!.enabled, false);
  assert.equal(engine.saved("d")!.content, "d edited");
  for (const state of m.states().slice(from)) {
    assert.equal(m.entryIn(state, "c"), undefined, "the deleted entry is not posted back");
    assert.equal(Boolean(m.entryIn(state, "b")!.enabled), false, "the Enabled click is not posted back undone");
    assert.equal(m.entryIn(state, "d")!.content, "d edited", "the edit is not posted back undone");
    assert.deepEqual(m.entryIn(state, "a")!.audience, ["writer"]);
  }
  m.close();
});

test("each save names what its action changed, though a read lands before it is sent", async () => {
  const engine = new Engine([row("a"), row("b"), row("c")]);
  const m = await mount(engine);
  engine.held.add("save");
  m.fold("a").open = true;
  await m.click("a", "writer");
  await m.send({ type: "delete", id: "c" });
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  // A read of the engine's rows as they stand, before the waiting saves are sent.
  await m.refresh();
  while (engine.of("save").some((c) => !c.answered)) {
    await m.answer(engine.next("save"));
  }
  assert.deepEqual(engine.of("save").map((c) => c.body!), [
    { entries: [{ id: "a", audience: ["writer"] }] },
    { delete: ["c"] },
    { entries: [{ id: "b", enabled: false }] },
  ]);
  assert.deepEqual(engine.rows.map((r) => r.id), ["a", "b"]);
  assert.equal(engine.saved("b")!.enabled, false);
  m.close();
});

test("of two reads under way, an earlier one answering after a later one changes nothing", async () => {
  const engine = new Engine([row("a", { content: "first" })]);
  const m = await mount(engine);
  engine.held.add("read");
  await m.refresh();
  engine.rows = [row("a", { content: "second" })];
  await m.refresh();
  const [earlier, later] = engine.of("read").filter((c) => !c.answered);
  await m.answer(later);
  const posted = m.states().length;
  assert.equal(m.entryIn(m.states().at(-1)!, "a")!.content, "second");
  await m.answer(earlier);
  assert.equal(m.states().length, posted, "the earlier answer is not applied");
  m.close();
});

test("the panel reads its entries again on guidance_changed, a failure of that read dropped", () => {
  const source = fs.readFileSync(path.join(process.cwd(), "src", "extension.ts"), "utf8");
  const start = source.indexOf('eventRegistry.subscribe("guidance_changed"');
  assert.ok(start >= 0);
  const subscription = source.slice(start, source.indexOf("});", start));
  assert.match(subscription, /projectGuidancePanel\?\.refresh\(\)\.catch\(\(\) => undefined\)/);
  const reload = source.slice(source.indexOf("prepareSkillLibraryFast: async"), source.indexOf("reportError:", source.indexOf("prepareSkillLibraryFast: async")));
  assert.match(reload, /projectGuidancePanel\?\.reloadRoles\(\)\.catch\(\(\) => undefined\)/);
});

// ---- the page's redraw -----------------------------------------------------------

test("a state equal to the one drawn is not drawn again; one whose roles differ is", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  const drawn = m.entryEl("a");
  await m.refresh();
  assert.equal(m.entryEl("a"), drawn, "an equal state is skipped");
  engine.roles = () => [...ROLES, { role_id: "scout", display_name: "Scout" }];
  await m.panel.reloadRoles();
  await settle();
  m.flush();
  assert.notEqual(m.entryEl("a"), drawn);
  assert.ok(m.boxes("a").some((b) => b.name === "scout"));
  m.close();
});

test("the same entry asked to be shown twice is shown twice", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  const before = m.scrolls();
  await m.panel.open("b");
  await settle();
  m.flush();
  // The user's attention leaves the entry's field before it is asked for again.
  (m.doc.activeElement as HTMLElement).blur();
  await m.panel.open("b");
  await settle();
  m.flush();
  assert.equal(m.scrolls() - before, 2);
  m.close();
});

test("an Enabled box whose save failed is drawn again as stored at the next read", async () => {
  const engine = new Engine([row("a")]);
  engine.refuse = () => "disk full";
  const m = await mount(engine);
  const enabled = m.entryEl("a")!.querySelector<HTMLInputElement>('[data-act="enabled"]')!;
  enabled.click();
  assert.equal(enabled.checked, false);
  await m.forward();
  assert.match(String(recorded.showErrorMessage.at(-1)![0]), /disk full/);
  await m.refresh();
  assert.equal(m.entryEl("a")!.querySelector<HTMLInputElement>('[data-act="enabled"]')!.checked, true);
  m.close();
});

test("a state dropped while a field was being edited is drawn when it comes again", async () => {
  const engine = new Engine([row("a", { content: "one" })]);
  const m = await mount(engine);
  const runtime = (m.dom.window as unknown as { OPSmartField: { isEditing(): boolean } }).OPSmartField;
  const editing = runtime.isEditing;
  runtime.isEditing = () => true;
  engine.rows = [row("a", { content: "two" })];
  await m.refresh();
  assert.ok(m.entryEl("a")!.textContent!.includes("one"));
  runtime.isEditing = editing;
  await m.refresh();
  assert.ok(m.entryEl("a")!.textContent!.includes("two"));
  m.close();
});

test("a rebuild keeps each fold open or closed", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  m.fold("a").open = true;
  engine.rows = [row("a", { content: "a again" }), row("b", { content: "b again" })];
  await m.refresh();
  assert.ok(m.entryEl("a")!.textContent!.includes("a again"), "rebuilt");
  assert.equal(m.fold("a").open, true);
  assert.equal(m.fold("b").open, false);
  m.close();
});

async function rebuilt(m: Mounted, engine: Engine): Promise<void> {
  engine.rows = engine.rows.map((r) => ({ ...r, content: `${r.content}.` }));
  await m.refresh();
}

test("a rebuild gives the focus back to an unticked box, a summary or a button, without scrolling", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  m.fold("a").open = true;
  const doc = m.doc;
  for (const [find, matches] of [
    [() => m.box("a", "reviewer"), (el: Element) => el.getAttribute("data-audience-name") === "reviewer"],
    [() => m.entryEl("a")!.querySelector("[data-fold-summary]") as HTMLElement, (el: Element) => el.hasAttribute("data-fold-summary")],
    [() => m.entryEl("a")!.querySelector('[data-act="down"]') as HTMLElement, (el: Element) => el.getAttribute("data-act") === "down"],
  ] as const) {
    const control = find();
    control.focus();
    const scrolls = m.scrolls();
    m.focusCalls.length = 0;
    await rebuilt(m, engine);
    assert.notEqual(doc.activeElement, control, "the control was rebuilt");
    assert.ok(matches(doc.activeElement!), doc.activeElement!.outerHTML);
    assert.equal(m.entryEl("a")!.contains(doc.activeElement), true);
    assert.deepEqual(m.focusCalls.map((c) => c.preventScroll), [true]);
    assert.equal(m.scrolls(), scrolls);
  }
  m.close();
});

test("the focus goes back to the control that held it, not to the box last ticked", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  engine.held.add("save");
  m.fold("a").open = true;
  await m.click("a", "writer");
  const button = m.entryEl("a")!.querySelector('[data-act="up"]') as HTMLElement;
  button.focus();
  await m.answer(engine.next("save"));
  await rebuilt(m, engine);
  assert.equal(m.doc.activeElement!.getAttribute("data-act"), "up");
  m.close();
});

test("the focus goes to the entry's summary where its box is gone", async () => {
  const engine = new Engine([row("a", { tags: ["only-oldrole"] })]);
  const m = await mount(engine);
  m.fold("a").open = true;
  const gone = m.box("a", "oldrole");
  gone.focus();
  gone.click();
  await m.forward();
  assert.equal(m.boxes("a").some((b) => b.name === "oldrole"), false);
  assert.ok(m.doc.activeElement!.hasAttribute("data-fold-summary"));
  assert.equal(m.entryEl("a")!.contains(m.doc.activeElement), true);
  m.close();
});

// ---- a save that fails, and an action no engine answers ------------------------------

/** The last smart-field reply the host posted for a field. */
function fieldReply(id: string): Record<string, unknown> | undefined {
  return (recorded.posted as Array<Record<string, unknown>>)
    .filter((m) => typeof m.type === "string" && String(m.type).startsWith("smartfield:") && m.fieldId === id)
    .at(-1);
}

test("a new entry whose first save is refused keeps its card and its text, and the field's retry saves it", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  let refusals = 0;
  engine.refuse = (body) => (named(body, id) && refusals++ === 0 ? "disk full" : null);
  const fieldId = `guidance:${id}:content`;
  await m.send({ type: "smartfield:save", fieldId, value: "Use SI units." });
  assert.equal(fieldReply(fieldId)!.type, "smartfield:error");
  assert.equal(engine.saved(id), undefined);
  assert.equal(m.entryIn(m.states().at(-1)!, id)!.content, "Use SI units.");
  // A read after the refusal: the engine has never held the entry.
  await m.refresh();
  assert.equal(m.entryIn(m.states().at(-1)!, id)!.content, "Use SI units.");
  assert.ok(m.entryEl(id), "the card stays");
  await m.send({ type: "smartfield:save", fieldId, value: "Use SI units." });
  assert.equal(fieldReply(fieldId)!.type, "smartfield:saved");
  assert.equal(engine.saved(id)!.content, "Use SI units.");
  m.close();
});

test("text typed into an entry whose save is refused keeps its text and its error across the read that follows, another entry taking the store's change", async () => {
  const engine = new Engine([row("a", { content: "stored" }), row("b")]);
  engine.refuse = (body) => (named(body, "a")?.content === "typed" ? "disk full" : null);
  const m = await mount(engine);
  const reads = engine.of("read").length;
  engine.rows = engine.rows.map((r) => (r.id === "b" ? { ...r, content: "b changed elsewhere" } : r));
  await m.send({ type: "smartfield:save", fieldId: "guidance:a:content", value: "typed" });
  assert.equal(fieldReply("guidance:a:content")!.type, "smartfield:error");
  assert.equal(engine.of("read").length, reads + 1, "read again");
  const last = m.states().at(-1)!;
  assert.equal(m.entryIn(last, "a")!.content, "typed");
  assert.equal(m.entryIn(last, "b")!.content, "b changed elsewhere");
  const field = m.entryEl("a")!.querySelector('[data-sf-id="guidance:a:content"]')!;
  assert.ok(field.textContent!.includes("typed"));
  assert.ok(field.classList.contains("op-sf--error"));
  assert.equal(field.querySelector(".op-sf-status")!.textContent, "disk full");
  assert.ok(m.entryEl("b")!.textContent!.includes("b changed elsewhere"));
  assert.equal(engine.saved("a")!.content, "stored");
  m.close();
});

test("a title typed while a new entry's first save is out is saved", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  engine.held.add("save");
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "Use SI units." });
  // A read that does not hold the entry, answering while its first save is out.
  await m.refresh();
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:title`, value: "Units" });
  while (engine.of("save").some((c) => !c.answered)) {
    await m.answer(engine.next("save"));
  }
  assert.equal(engine.saved(id)!.title, "Units");
  assert.equal(engine.saved(id)!.content, "Use SI units.");
  m.close();
});

test("a new entry a held-back save's answer held is served: deleted elsewhere, a later read drops it", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  engine.held.add("save");
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "Use SI units." });
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  await m.answer(engine.next("save"));
  await m.fail(engine.next("save"), "disk full");
  assert.equal(engine.saved(id)!.content, "Use SI units.");
  // Another writer deletes the entry the first save stored.
  engine.rows = engine.rows.filter((r) => r.id !== id);
  await m.refresh();
  assert.equal(m.entryIn(m.states().at(-1)!, id), undefined);
  m.close();
});

/** A client provider the test switches: the engine, a rejection, or nothing. */
function switchable(engine: Engine) {
  const provider = { mode: "engine" as "engine" | "reject" | "none" };
  return {
    provider,
    call: async () => {
      if (provider.mode === "reject") {
        throw new Error("provider down");
      }
      return provider.mode === "none" ? undefined : engine.client;
    },
  };
}

/** A later save of another entry: it names that entry alone. */
async function laterSaveNamesNoTick(m: Mounted, engine: Engine, other: string): Promise<void> {
  await m.send({ type: "toggle-enabled", id: other, enabled: false });
  assert.deepEqual(engine.of("save").at(-1)!.body, { entries: [{ id: other, enabled: false }] });
  assert.deepEqual(engine.saved("a")!.tags, []);
}

test("a tick whose save finds the engine gone ends drawn as stored, the failure shown", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  engine.held.add("save");
  m.fold("a").open = true;
  await m.click("a", "writer");
  assert.equal(m.box("a", "writer").checked, true);
  await m.fail(engine.next("save"), "connect ECONNREFUSED");
  assert.equal(m.box("a", "writer").checked, false);
  assert.match(String(recorded.showErrorMessage.at(-1)![0]), /ECONNREFUSED/);
  engine.held.delete("save");
  await laterSaveNamesNoTick(m, engine, "b");
  m.close();
});

test("a tick the client provider rejects at the message ends drawn as stored, the failure shown", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const client = switchable(engine);
  const m = await mount(engine, { provider: client.call });
  m.fold("a").open = true;
  client.provider.mode = "reject";
  await m.click("a", "writer");
  assert.equal(m.box("a", "writer").checked, false);
  assert.match(String(recorded.showErrorMessage.at(-1)![0]), /provider down/);
  assert.equal(engine.of("save").length, 0);
  client.provider.mode = "engine";
  await laterSaveNamesNoTick(m, engine, "b");
  m.close();
});

test("two ticks no engine answers end drawn as stored, the failure shown", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const client = switchable(engine);
  const m = await mount(engine, { provider: client.call });
  m.fold("a").open = true;
  client.provider.mode = "none";
  await m.click("a", "writer");
  await m.click("a", "reviewer");
  assert.deepEqual(m.boxes("a").filter((b) => b.checked), []);
  assert.equal(recorded.showWarningMessage.length, 1);
  assert.match(String(recorded.showWarningMessage[0][0]), /not connected/);
  assert.equal(engine.of("save").length, 0);
  client.provider.mode = "engine";
  await laterSaveNamesNoTick(m, engine, "b");
  m.close();
});

test("a queued save that finds no client when it is sent is a failed save, its tick drawn as stored", async () => {
  const engine = new Engine([row("a"), row("b"), row("c")]);
  const client = switchable(engine);
  const m = await mount(engine, { provider: client.call });
  engine.held.add("save");
  m.fold("a").open = true;
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  await m.click("a", "writer");
  assert.equal(engine.of("save").length, 1, "the tick's save waits");
  client.provider.mode = "none";
  await m.answer(engine.next("save"));
  assert.equal(engine.of("save").length, 1, "the tick's save was not sent");
  assert.equal(m.box("a", "writer").checked, false);
  assert.match(String(recorded.showErrorMessage.at(-1)![0]), /not connected/);
  client.provider.mode = "engine";
  engine.held.delete("save");
  await laterSaveNamesNoTick(m, engine, "c");
  m.close();
});

// ---- no read applied while a save is unanswered --------------------------------------

test("a read from before a tick and an Enabled switch-off answering while they are out is not applied", async () => {
  const engine = new Engine([row("a"), row("b"), row("c")]);
  const m = await mount(engine);
  engine.held.add("save");
  m.fold("a").open = true;
  await m.click("a", "writer");
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  const posted = m.states().length;
  await m.refresh();
  assert.equal(m.states().length, posted, "the read is not applied");
  await m.send({ type: "move", id: "c", dir: "up" });
  while (engine.of("save").some((c) => !c.answered)) {
    await m.answer(engine.next("save"));
  }
  assert.equal(engine.saved("b")!.enabled, false);
  assert.deepEqual(engine.rows.map((r) => r.id), ["a", "c", "b"]);
  m.close();
});

test("a new entry's first save out, a read without it answering, another entry switched off: the engine holds the new entry", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  engine.held.add("save");
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "Use SI units." });
  await m.refresh();
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  while (engine.of("save").some((c) => !c.answered)) {
    await m.answer(engine.next("save"));
  }
  assert.equal(engine.saved(id)!.content, "Use SI units.");
  assert.equal(engine.saved("b")!.enabled, false);
  m.close();
});

test("a Delete, and a read from before it answering while a later save waits: no state shows the entry again and no save brings it back", async () => {
  const engine = new Engine([row("a"), row("b"), row("c")]);
  const m = await mount(engine);
  engine.held.add("save");
  await m.send({ type: "delete", id: "c" });
  const from = m.states().length;
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  await m.refresh();
  await m.send({ type: "move", id: "b", dir: "up" });
  while (engine.of("save").some((c) => !c.answered)) {
    await m.answer(engine.next("save"));
  }
  for (const state of m.states().slice(from)) {
    assert.equal(m.entryIn(state, "c"), undefined);
  }
  for (const save of engine.of("save").slice(1)) {
    assert.equal(named(save.body, "c"), undefined);
    assert.equal((save.body!.order ?? []).includes("c"), false);
  }
  assert.deepEqual(engine.rows.map((r) => r.id), ["b", "a"]);
  m.close();
});

// ---- what no test held ----------------------------------------------------------------

test("a save that succeeded clears the audience it carried: a later save of another entry does not name it", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  m.fold("a").open = true;
  await m.click("a", "writer");
  assert.deepEqual(engine.saved("a")!.tags, ["only-writer"]);
  // Another writer changes the entry's audience; the panel reads it.
  engine.rows = engine.rows.map((r) => (r.id === "a" ? { ...r, tags: ["only-main"] } : r));
  await m.refresh();
  assert.deepEqual(m.entryIn(m.states().at(-1)!, "a")!.audience, ["main"]);
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  assert.deepEqual(engine.of("save").at(-1)!.body, { entries: [{ id: "b", enabled: false }] });
  assert.deepEqual(engine.saved("a")!.tags, ["only-main"]);
  m.close();
});

test("a save's answer held back counts as a read: an older read answering after the queue has drained changes nothing", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  engine.held.add("read");
  engine.held.add("save");
  await m.refresh();
  m.fold("a").open = true;
  await m.click("a", "writer");
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  await m.answer(engine.next("save"));
  await m.fail(engine.next("save"), "disk full");
  const posted = m.states().length;
  await m.answer(engine.next("read"));
  assert.equal(m.states().length, posted, "the older read is not applied");
  m.close();
});

test("the role list is not posted ahead of the entries", async () => {
  const engine = new Engine([row("a")]);
  engine.held.add("read");
  const m = await mount(engine);
  assert.equal(engine.of("roles").length, 1);
  assert.equal(m.states().length, 0, "nothing posted while the entries are out");
  await m.answer(engine.next("read"));
  assert.equal(m.states().length, 1);
  assert.equal(m.states()[0].entries.length, 1);
  assert.ok(m.states()[0].roles);
  m.close();
});

test("an earlier read of the role list answering after a later one changes nothing", async () => {
  const engine = new Engine([row("a")]);
  engine.held.add("roles");
  engine.roles = (n) => (n === 1 ? ROLES : [...ROLES, { role_id: "scout", display_name: "Scout" }]);
  const m = await mount(engine);
  void m.panel.reloadRoles();
  await settle();
  const [earlier, later] = engine.of("roles");
  await m.answer(later);
  await m.answer(earlier);
  assert.ok(m.states().at(-1)!.roles!.some((r) => r.role_id === "scout"));
  assert.ok(m.boxes("a").some((b) => b.name === "scout"));
  m.close();
});

test("a role id holding a double quote reads back from its box as it was", async () => {
  const engine = new Engine([row("a")]);
  engine.roles = () => [{ role_id: 'wr"iter', display_name: "Writer" }];
  const m = await mount(engine);
  m.fold("a").open = true;
  const box = m.boxes("a").find((b) => b.label === "Writer")!;
  assert.equal(box.name, 'wr"iter');
  m.box("a", 'wr"iter').click();
  assert.deepEqual(m.fromPage.at(-1), { type: "set-audience", id: "a", names: ['wr"iter'] });
  m.close();
});

test("a state whose rendered path differs is drawn", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  assert.equal(m.doc.getElementById("rendered")!.textContent, "Rendered: .openphysics/generated/project_guidance.md");
  engine.renderedPath = ".openphysics/generated/guidance.md";
  await m.refresh();
  assert.equal(m.doc.getElementById("rendered")!.textContent, "Rendered: .openphysics/generated/guidance.md");
  m.close();
});

test("a role with no display name is shown by its id", async () => {
  const engine = new Engine([row("a", { tags: ["only-writer"] })]);
  engine.roles = () => [{ role_id: "writer" }];
  const m = await mount(engine);
  assert.equal(m.summary("a"), "Audience: writer");
  assert.deepEqual(m.boxes("a").map((b) => b.label), ["Main agents", "writer"]);
  m.close();
});

test("the fold's boxes are a group named by its summary and described by the line beneath", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  const ids = new Set<string>();
  for (const id of ["a", "b"]) {
    const group = m.entryEl(id)!.querySelector('[role="group"]')!;
    assert.ok(group.querySelector("[data-audience]"));
    const label = m.doc.getElementById(group.getAttribute("aria-labelledby")!)!;
    const note = m.doc.getElementById(group.getAttribute("aria-describedby")!)!;
    assert.ok(label.hasAttribute("data-fold-summary") && m.entryEl(id)!.contains(label));
    assert.equal(note.textContent, "With none ticked, the entry is for every agent.");
    assert.ok(m.entryEl(id)!.contains(note));
    ids.add(label.id).add(note.id);
  }
  assert.equal(ids.size, 4, "each entry's ids are its own");
  m.close();
});

test("an entry asked to be shown takes the caret in its content field, the focus being on another entry's control", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  (m.entryEl("a")!.querySelector('[data-act="up"]') as HTMLElement).focus();
  await m.panel.open("b");
  await settle();
  m.flush();
  const field = m.entryEl("b")!.querySelector('[data-sf-id="guidance:b:content"]')!;
  assert.ok(field.contains(m.doc.activeElement), m.doc.activeElement!.outerHTML.slice(0, 80));
  m.close();
});

// ---- the saves that name what they change ------------------------------------------

/** Answer every save still out, in turn. */
async function drain(m: Mounted, engine: Engine): Promise<void> {
  while (engine.of("save").some((c) => !c.answered)) {
    await m.answer(engine.next("save"));
  }
}

/** Type into an entry's field on the page and leave it, which saves it. */
async function type(m: Mounted, id: string, field: string, value: string): Promise<void> {
  const editor = m.entryEl(id)!.querySelector<HTMLTextAreaElement>(`[data-sf-id="guidance:${id}:${field}"] .op-sf-input`)!;
  editor.focus();
  editor.value = value;
  editor.dispatchEvent(new m.dom.window.Event("input", { bubbles: true }));
  editor.blur();
  await m.forward();
}

test("Enabled off then on while the first save is unanswered ends on", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  engine.held.add("save");
  await m.send({ type: "toggle-enabled", id: "a", enabled: false });
  await m.send({ type: "toggle-enabled", id: "a", enabled: true });
  await drain(m, engine);
  assert.deepEqual(engine.of("save").map((c) => c.body), [
    { entries: [{ id: "a", enabled: false }] },
    { entries: [{ id: "a", enabled: true }] },
  ]);
  assert.equal(engine.saved("a")!.enabled, true);
  assert.equal(m.entryIn(m.states().at(-1)!, "a")!.enabled, true);
  m.close();
});

test("a new entry deleted before its first answer stays deleted", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  engine.held.add("save");
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "Use SI units." });
  await m.send({ type: "delete", id });
  await drain(m, engine);
  assert.deepEqual(engine.of("save").at(-1)!.body, { delete: [id] });
  assert.equal(engine.saved(id), undefined);
  assert.equal(m.entryIn(m.states().at(-1)!, id), undefined);
  m.close();
});

test("a move up then down ends where it began", async () => {
  const engine = new Engine([row("a"), row("b"), row("c")]);
  const m = await mount(engine);
  engine.held.add("save");
  await m.send({ type: "move", id: "c", dir: "up" });
  await m.send({ type: "move", id: "c", dir: "down" });
  await drain(m, engine);
  assert.deepEqual(engine.of("save").map((c) => c.body), [{ order: ["a", "c", "b"] }, { order: ["a", "b", "c"] }]);
  assert.deepEqual(engine.rows.map((r) => r.id), ["a", "b", "c"]);
  m.close();
});

test("a Delete and a move reach the engine", async () => {
  const engine = new Engine([row("a"), row("b"), row("c")]);
  const m = await mount(engine);
  await m.send({ type: "delete", id: "b" });
  await m.send({ type: "move", id: "c", dir: "up" });
  assert.deepEqual(engine.rows.map((r) => r.id), ["c", "a"]);
  assert.deepEqual(m.states().at(-1)!.entries.map((e) => e.id), ["c", "a"]);
  m.close();
});

test("a new entry whose first save is refused is sent whole again at the next ask, with its audience", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  m.fold(id).open = true;
  await m.click(id, "writer");
  let refusals = 0;
  engine.refuse = (body) => (named(body, id) && refusals++ === 0 ? "disk full" : null);
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "Use SI units." });
  assert.equal(engine.saved(id), undefined);
  assert.ok(m.entryEl(id), "the card stays after the read");
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  assert.deepEqual(engine.of("save").at(-1)!.body, {
    entries: [
      { id: "b", enabled: false },
      { id, title: "", content: "Use SI units.", enabled: true, audience: ["writer"] },
    ],
  });
  assert.deepEqual(engine.saved(id)!.tags, ["only-writer"]);
  assert.equal(engine.saved("b")!.enabled, false);
  m.close();
});

test("a new entry moved up before its first save lands where its card stands", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  await m.send({ type: "move", id, dir: "up" });
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "Use SI units." });
  assert.deepEqual(engine.of("save").at(-1)!.body, {
    entries: [{ id, title: "", content: "Use SI units.", enabled: true }],
    order: ["a", id, "b"],
  });
  assert.deepEqual(engine.rows.map((r) => r.id), ["a", id, "b"]);
  assert.deepEqual(m.states().at(-1)!.entries.map((e) => e.id), ["a", id, "b"]);
  m.close();
});

test("a tick behind an unanswered edit: each save names its own field and both land", async () => {
  const engine = new Engine([row("a", { tags: ["notation"] })]);
  const m = await mount(engine);
  engine.held.add("save");
  m.fold("a").open = true;
  await m.send({ type: "smartfield:save", fieldId: "guidance:a:content", value: "Edited." });
  await m.click("a", "writer");
  await drain(m, engine);
  assert.deepEqual(engine.of("save").map((c) => c.body), [
    { entries: [{ id: "a", content: "Edited." }] },
    { entries: [{ id: "a", audience: ["writer"] }] },
  ]);
  assert.deepEqual([engine.saved("a")!.content, engine.saved("a")!.tags], ["Edited.", ["notation", "only-writer"]]);
  const last = m.entryIn(m.states().at(-1)!, "a")!;
  assert.deepEqual([last.content, last.audience, last.labels], ["Edited.", ["writer"], ["notation"]]);
  m.close();
});

test("a tick on an entry no answer has listed sends it whole with its audience, and no tags", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  engine.held.add("save");
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "Use SI units." });
  m.fold(id).open = true;
  await m.click(id, "main");
  await drain(m, engine);
  assert.deepEqual(engine.of("save").map((c) => c.body), [
    { entries: [{ id, title: "", content: "Use SI units.", enabled: true }] },
    { entries: [{ id, title: "", content: "Use SI units.", enabled: true, audience: ["main"] }] },
  ]);
  assert.deepEqual(engine.saved(id)!.tags, ["only-main"]);
  m.close();
});

test("an emptied content is refused in the field with its sentence, nothing is sent, and the next list drawn shows the stored text", async () => {
  const engine = new Engine([row("a", { content: "Stored text." }), row("b")]);
  const m = await mount(engine);
  await type(m, "a", "content", "   ");
  const field = () => m.entryEl("a")!.querySelector('[data-sf-id="guidance:a:content"]')!;
  assert.equal(fieldReply("guidance:a:content")!.message, GUIDANCE_SAVE_TEXT.emptiedContent);
  assert.equal(field().querySelector(".op-sf-status")!.textContent, GUIDANCE_SAVE_TEXT.emptiedContent);
  assert.equal(engine.of("save").length, 0);
  assert.equal(engine.saved("a")!.content, "Stored text.");
  engine.rows = engine.rows.map((r) => (r.id === "b" ? { ...r, content: "b changed elsewhere" } : r));
  await m.refresh();
  assert.ok(field().textContent!.includes("Stored text."));
  assert.equal(field().classList.contains("op-sf--error"), false);
  m.close();
});

test("a list without named_saves is not saved: each action says the engine is older, and the list is read again", async () => {
  const engine = new Engine([row("a"), row("b")]);
  engine.namedSaves = false;
  const m = await mount(engine);
  const reads = engine.of("read").length;
  await m.send({ type: "toggle-enabled", id: "a", enabled: false });
  assert.equal(recorded.showErrorMessage.at(-1)![0], GUIDANCE_SAVE_TEXT.olderEngine);
  await m.send({ type: "delete", id: "b" });
  await m.send({ type: "move", id: "b", dir: "up" });
  await m.send({ type: "smartfield:save", fieldId: "guidance:a:content", value: "Edited." });
  assert.equal(fieldReply("guidance:a:content")!.message, GUIDANCE_SAVE_TEXT.olderEngine);
  assert.equal(engine.of("save").length, 0);
  assert.equal(engine.of("read").length, reads + 4);
  assert.deepEqual(engine.rows.map((r) => [r.id, r.enabled, r.content]), [["a", true, "a content"], ["b", true, "b content"]]);
  assert.deepEqual(m.states().at(-1)!.entries.map((e) => e.id), ["a", "b"]);
  m.close();
});

test("with no list read, a new entry is not saved and the field says the entries could not be read", async () => {
  const engine = new Engine([row("a")]);
  engine.held.add("read");
  const m = await mount(engine);
  await m.fail(engine.next("read"), "engine busy");
  engine.held.delete("read");
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "Use SI units." });
  assert.equal(fieldReply(`guidance:${id}:content`)!.message, GUIDANCE_SAVE_TEXT.noList);
  assert.equal(engine.of("save").length, 0);
  // The read the refusal started brings the list; the new entry stays, and
  // the field's retry saves it.
  assert.deepEqual(m.states().at(-1)!.entries.map((e) => e.id), ["a", id]);
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "Use SI units." });
  assert.equal(fieldReply(`guidance:${id}:content`)!.type, "smartfield:saved");
  assert.equal(engine.saved(id)!.content, "Use SI units.");
  m.close();
});

test("a save queued under the marker is not sent once a read has come back without it", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  engine.held.add("save");
  await m.send({ type: "toggle-enabled", id: "a", enabled: false });
  await m.send({ type: "delete", id: "b" });
  // The engine is replaced by an older one; a read answers without the marker.
  engine.namedSaves = false;
  await m.refresh();
  await m.fail(engine.next("save"), "connect ECONNREFUSED");
  assert.equal(engine.of("save").length, 1, "the queued delete was not sent");
  assert.equal(recorded.showErrorMessage.at(-1)![0], GUIDANCE_SAVE_TEXT.olderEngine);
  assert.deepEqual(engine.rows.map((r) => r.id), ["a", "b"]);
  m.close();
});

test("an HTTP refusal carries no marker and does not read as an older engine", async () => {
  const engine = new Engine([row("a"), row("b")]);
  engine.refuse = (body) => (named(body, "a") ? "Entry a: content must be text." : null);
  const m = await mount(engine);
  await m.send({ type: "toggle-enabled", id: "a", enabled: false });
  assert.match(String(recorded.showErrorMessage.at(-1)![0]), /content must be text/);
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  assert.equal(engine.saved("b")!.enabled, false);
  m.close();
});

test("Delete of a card never saved takes it off the page at once and sends nothing", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  (m.doc.getElementById("add") as HTMLElement).click();
  await m.forward();
  const id = m.states().at(-1)!.focusEntryId!;
  assert.ok(m.entryEl(id));
  // The click moves the focus off the new card's field.
  (m.doc.activeElement as HTMLElement).blur();
  (m.entryEl(id)!.querySelector('[data-act="delete"]') as HTMLElement).click();
  await m.forward();
  assert.equal(m.entryEl(id), undefined);
  assert.equal(engine.of("save").length, 0);
  m.close();
});

test("white space typed into a new card sends nothing and the card stays", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  await type(m, id, "content", " \t　 ");
  assert.equal(fieldReply(`guidance:${id}:content`)!.type, "smartfield:saved");
  assert.equal(engine.of("save").length, 0);
  assert.ok(m.entryEl(id));
  m.close();
});

test("a refused field's error ends once a later save stores the entry with the field's text", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  let refusals = 0;
  engine.refuse = (body) => (named(body, id) && refusals++ === 0 ? "disk full" : null);
  await type(m, id, "content", "Use SI units. ");
  const status = () => m.entryEl(id)!.querySelector(`[data-sf-id="guidance:${id}:content"] .op-sf-status`)!.textContent;
  assert.equal(status(), "disk full");
  // A read in which the engine does not hold the entry keeps the refusal.
  await m.refresh();
  assert.equal(status(), "disk full");
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  assert.equal(engine.saved(id)!.content, "Use SI units.");
  assert.deepEqual((m.states().at(-1) as unknown as { fieldErrors: unknown[] }).fieldErrors, []);
  assert.equal(status(), "");
  m.close();
});

test("a refused field whose text the engine does not hold keeps its error though its entry is listed", async () => {
  const engine = new Engine([row("a", { content: "stored" }), row("b")]);
  engine.refuse = (body) => (named(body, "a")?.content === "typed" ? "disk full" : null);
  const m = await mount(engine);
  await m.send({ type: "smartfield:save", fieldId: "guidance:a:content", value: "typed" });
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  assert.deepEqual((m.states().at(-1) as unknown as { fieldErrors: unknown[] }).fieldErrors, [
    { fieldId: "guidance:a:content", message: "disk full" },
  ]);
  m.close();
});

test("a card whose first save is out: emptying its content is refused and its text kept, and a tick then is saved", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  engine.held.add("save");
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "Use SI units." });
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "   " });
  assert.deepEqual(fieldReply(`guidance:${id}:content`), {
    type: "smartfield:error",
    fieldId: `guidance:${id}:content`,
    message: GUIDANCE_SAVE_TEXT.emptiedContent,
  });
  await m.send({ type: "set-audience", id, names: ["main"] });
  await drain(m, engine);
  assert.equal(engine.of("save").length, 2, "the tick was saved");
  assert.deepEqual(engine.saved(id)!.tags, ["only-main"]);
  assert.equal(engine.saved(id)!.content, "Use SI units.");
  const last = m.entryIn(m.states().at(-1)!, id)!;
  assert.deepEqual([last.content, last.audience], ["Use SI units.", ["main"]]);
  m.close();
});

test("a new card whose first save was refused may be emptied, and is then held unsaved", async () => {
  const engine = new Engine([row("a")]);
  engine.refuse = () => "disk full";
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "Use SI units." });
  await m.send({ type: "smartfield:save", fieldId: `guidance:${id}:content`, value: "" });
  assert.equal(fieldReply(`guidance:${id}:content`)!.type, "smartfield:saved");
  assert.equal(engine.of("save").length, 1);
  m.close();
});

test("an edit of an entry another writer deleted, the list read since, says so in the panel's error message, by itself, and sends nothing", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  engine.rows = engine.rows.filter((r) => r.id !== "b");
  await m.refresh();
  await m.send({ type: "smartfield:save", fieldId: "guidance:b:content", value: "typed" });
  assert.deepEqual(recorded.showErrorMessage.at(-1), [GUIDANCE_SAVE_TEXT.notHeld]);
  assert.equal(m.entryEl("b"), undefined, "the entry's card has left the page");
  assert.deepEqual(
    (m.states().at(-1) as unknown as { fieldErrors: unknown[] }).fieldErrors,
    [],
    "no refusal is kept for an entry not held",
  );
  assert.equal(engine.of("save").length, 0);
  assert.equal(engine.saved("b"), undefined);
  m.close();
});

test("a refusal of an earlier text is not laid over a later one, which a later save would carry", async () => {
  const engine = new Engine([row("a")]);
  const m = await mount(engine);
  await m.send({ type: "add" });
  const id = m.states().at(-1)!.focusEntryId!;
  const fieldId = `guidance:${id}:content`;
  engine.held.add("save");
  let refusals = 0;
  engine.refuse = (body) => (named(body, id)?.content === "A" && refusals++ === 0 ? "disk full" : null);
  await m.send({ type: "smartfield:save", fieldId, value: "A" });
  await m.send({ type: "smartfield:save", fieldId, value: "B" });
  await m.answer(engine.next("save"));
  // The new card goes whole with this save, as it stands in the list.
  await m.send({ type: "toggle-enabled", id: "a", enabled: false });
  await drain(m, engine);
  assert.equal(engine.saved(id)!.content, "B");
  assert.equal(m.entryIn(m.states().at(-1)!, id)!.content, "B");
  assert.equal(fieldReply(fieldId)!.type, "smartfield:saved");
  m.close();
});

test("a tick sends a name the entry's tags hold as its tag holds it", async () => {
  const engine = new Engine([row("a", { tags: ["Only-OldRole", " only-Ᲊx", "notation"] })]);
  const m = await mount(engine);
  m.fold("a").open = true;
  await m.click("a", "writer");
  assert.deepEqual(engine.of("save").at(-1)!.body, { entries: [{ id: "a", audience: ["writer", "OldRole", "Ᲊx"] }] });
  assert.deepEqual(engine.saved("a")!.tags, ["Only-OldRole", " only-Ᲊx", "notation", "only-writer"]);
  m.close();
});

test("a stored bare only- there and back: a tick keeps it, an untick of the other box leaves it alone", async () => {
  const engine = new Engine([row("a", { tags: ["only-", "label"] })]);
  const m = await mount(engine);
  m.fold("a").open = true;
  assert.deepEqual(m.boxes("a").filter((b) => b.checked).map((b) => b.name), [""]);
  await m.click("a", "writer");
  assert.deepEqual(engine.of("save").at(-1)!.body, { entries: [{ id: "a", audience: ["writer", ""] }] });
  assert.deepEqual(engine.saved("a")!.tags, ["only-", "label", "only-writer"]);
  await m.click("a", "writer");
  assert.deepEqual(engine.of("save").at(-1)!.body, { entries: [{ id: "a", audience: [""] }] });
  assert.deepEqual(engine.saved("a")!.tags, ["only-", "label"]);
  assert.deepEqual(m.boxes("a").filter((b) => b.checked).map((b) => b.name), [""]);
  m.close();
});

test("an agent's lesson that arrived after the read, or was refined since, is named by no save and keeps its text", async () => {
  const engine = new Engine([row("a"), row("b"), row("c"), row("L2", { enabled: false, author_kind: "agent" })]);
  const m = await mount(engine);
  engine.rows = [...engine.rows, row("L1", { enabled: false, author_kind: "agent", content: "a lesson" })];
  m.fold("a").open = true;
  // The agent refines L2 after every list the panel has taken.
  let refines = 0;
  const refine = () => {
    refines += 1;
    engine.rows = engine.rows.map((r) => (r.id === "L2" ? { ...r, content: `refined ${refines}` } : r));
  };
  refine();
  await m.send({ type: "toggle-enabled", id: "a", enabled: false });
  refine();
  await m.send({ type: "smartfield:save", fieldId: "guidance:b:content", value: "b edited" });
  refine();
  await m.click("a", "writer");
  refine();
  await m.send({ type: "move", id: "c", dir: "up" });
  refine();
  await m.send({ type: "delete", id: "b" });
  assert.equal(engine.of("save").length, 5);
  for (const save of engine.of("save")) {
    for (const lesson of ["L1", "L2"]) {
      assert.equal(named(save.body, lesson), undefined);
      assert.equal((save.body!.delete ?? []).includes(lesson), false);
    }
  }
  assert.equal(engine.saved("L1")!.content, "a lesson");
  assert.equal(engine.saved("L2")!.content, "refined 5");
  m.close();
});

test("an entry another writer deleted is not created again by any action on it or beside it", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  engine.rows = engine.rows.filter((r) => r.id !== "b");
  m.fold("b").open = true;
  await m.send({ type: "toggle-enabled", id: "a", enabled: false });
  await m.send({ type: "smartfield:save", fieldId: "guidance:a:content", value: "a edited" });
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  await m.send({ type: "smartfield:save", fieldId: "guidance:b:content", value: "b edited" });
  await m.send({ type: "set-audience", id: "b", names: ["writer"] });
  await m.send({ type: "move", id: "b", dir: "up" });
  assert.equal(engine.saved("b"), undefined);
  assert.deepEqual(engine.rows.map((r) => [r.id, r.enabled, r.content]), [["a", false, "a edited"]]);
  m.close();
});

test("the marker is taken from a save's answer: after one without it, the next action says the engine is older", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  engine.namedSaves = false;
  await m.send({ type: "toggle-enabled", id: "a", enabled: false });
  assert.equal(engine.saved("a")!.enabled, false);
  await m.send({ type: "toggle-enabled", id: "b", enabled: false });
  assert.equal(engine.of("save").length, 1);
  assert.equal(recorded.showErrorMessage.at(-1)![0], GUIDANCE_SAVE_TEXT.olderEngine);
  m.close();
});

test("a read begun before a save that answers after the save's answer changes nothing", async () => {
  const engine = new Engine([row("a"), row("b")]);
  const m = await mount(engine);
  engine.held.add("read");
  await m.refresh();
  await m.send({ type: "toggle-enabled", id: "a", enabled: false });
  assert.equal(m.entryIn(m.states().at(-1)!, "a")!.enabled, false);
  const posted = m.states().length;
  await m.answer(engine.next("read"));
  assert.equal(m.states().length, posted, "the read from before the save is not applied");
  assert.equal(m.entryIn(m.states().at(-1)!, "a")!.enabled, false);
  m.close();
});

// ---- what stays as it is ---------------------------------------------------------

test("the wizard's page holds none of the fold's styles", () => {
  resetVscodeMock();
  const wizard = new WizardPanel({
    context: { extensionUri: vscode.Uri.file("/ext") } as unknown as vscode.ExtensionContext,
    clientProvider: async () => undefined,
    workspaceRoot: undefined,
    appendLine: () => undefined,
    refresh: async () => undefined,
  } as never) as unknown as { renderHtml(webview: vscode.Webview): string };
  const html = wizard.renderHtml(makeWebviewPanel().webview);
  const selectors = [...guidanceAudienceStyles().matchAll(/\.([\w-]+)/g)].map((match) => match[1]);
  assert.ok(selectors.length >= 3);
  for (const selector of new Set(selectors)) {
    assert.equal(html.includes(selector), false, selector);
  }
  assert.ok(T.empty.length > 0);
});
