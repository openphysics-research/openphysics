import { recorded, resetVscodeMock, vscodeMock } from "./vscodeMock";
import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import { JSDOM } from "jsdom";
import type { BackendClient } from "../backendClient";
import { ProjectPanel } from "../panels/projectPanel";
import { installKatexStub, mathSources } from "./katexStub";
import { installSmartFieldRuntime } from "./smartFieldRuntime";

type Settings = Awaited<ReturnType<BackendClient["settings"]>>;
type Client = Pick<BackendClient, "settings" | "getPendingConfigEdit" | "patchSetting" | "resolvePendingConfigEdit">;
type Provider = () => Promise<Client | undefined>;
type Frame = Record<string, unknown> & { type: string };
const settings = { research_question: "What is the reference value?", conventions: ["first", "second"] };
const quotedQuestion = '"research_question"';

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(res => { resolve = res; });
  return { promise, resolve };
}

function pending(fields: Record<string, unknown>, editToken = "shown") {
  return { pending_edit: { fields, edit_token: editToken } };
}

function client(overrides: Partial<Client> = {}): Client {
  return {
    settings: async () => settings,
    getPendingConfigEdit: async () => ({ pending_edit: null }),
    patchSetting: async () => assert.fail("unexpected save"),
    resolvePendingConfigEdit: async () => assert.fail("unexpected resolve"),
    ...overrides,
  };
}

function createPanel(provider: Provider) {
  resetVscodeMock();
  const logs: string[] = [];
  const panel = new ProjectPanel(
    { extensionUri: vscodeMock.Uri.file("/extension") } as never,
    async () => await provider() as BackendClient | undefined,
    line => logs.push(line),
  );
  return { panel, logs };
}

function posts(type: string): Frame[] {
  return (recorded.posted as Frame[]).filter(message => message.type === type);
}

function mount(t: TestContext) {
  const view = recorded.webviewPanels.at(-1)!;
  const dom = new JSDOM(String(view.webview.html), { runScripts: "outside-only" });
  t.after(() => dom.window.close());
  const doc = dom.window.document;
  const sent: Frame[] = [];
  Object.assign(dom.window, {
    acquireVsCodeApi: () => ({ postMessage: (message: Frame) => sent.push(structuredClone(message)) }),
  });
  installSmartFieldRuntime(dom);
  installKatexStub(dom);
  for (const script of doc.querySelectorAll("script:not([src])")) {
    dom.window.eval(script.textContent!);
  }
  const deliver = (message: unknown) =>
    dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data: structuredClone(message) }));
  let next = 0;
  return {
    doc, sent, view, deliver,
    receive: (message: unknown): Promise<void> => view.__receive(message),
    drain() {
      for (const message of view.__posts.slice(next)) { deliver(message); }
      next = view.__posts.length;
    },
    row: (name: string) => doc.querySelector<HTMLElement>(`[data-path="${name}"]`)!,
    block: (name: string) => doc.querySelector<HTMLElement>(`[data-staged-name="${name}"]`)!,
    buttons: () => [...doc.querySelectorAll<HTMLButtonElement>(".pending-edit button")],
    input: (name: string) => doc.querySelector<HTMLTextAreaElement>(`[data-path="${name}"] textarea`)!,
    focus(name: string) {
      this.row(name).querySelector<HTMLElement>(".op-sf-view")!.click();
      const input = this.input(name);
      assert.equal(doc.activeElement, input);
      return input;
    },
    read(name: string) {
      const input = this.focus(name);
      const value = input.value;
      input.blur();
      return value;
    },
    type(name: string, value: string) {
      const input = this.focus(name);
      input.value = value;
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      return input;
    },
    edit(name: string, value: string) {
      this.type(name, value).blur();
    },
    resolve(index: number) {
      this.buttons()[index].click();
      const message = this.sent.at(-1)!;
      assert.equal(message.type, "resolve-pending-edit");
      assert.equal(typeof message.requestId, "string");
      return { message, done: this.receive(message) };
    },
  };
}

async function open(t: TestContext, provider: Provider) {
  const { panel, logs } = createPanel(provider);
  await panel.open();
  const page = mount(t);
  assert.deepEqual(page.sent.splice(0), [{ type: "ready" }]);
  await page.receive({ type: "ready" });
  page.drain();
  return { panel, logs, page };
}

test("the first fields frame mounts the two fields and uses the effective config", async t => {
  const { page } = await open(t, async () => client());
  assert.deepEqual(recorded.webviewPanelArgs[0].slice(0, 3), [
    "openphysicsProject", "OpenPhysics Project", vscodeMock.ViewColumn.Active,
  ]);
  assert.equal(page.doc.querySelector("h1")!.textContent, "Project");
  assert.equal(page.doc.querySelector<HTMLElement>("#loading")!.hidden, true);
  assert.equal(page.doc.querySelectorAll("textarea").length, 2);
  assert.equal(page.read("research_question"), settings.research_question);
  assert.equal(page.read("conventions"), "first\nsecond");
});

test("refresh skips a closed panel and claims the open panel's client before the first microtask", async () => {
  let asks = 0;
  const { panel } = createPanel(async () => { ++asks; return undefined; });
  await panel.refresh();
  assert.equal(asks, 0);
  await panel.open();
  const refresh = panel.refresh();
  assert.equal(asks, 2);
  await refresh;
  assert.deepEqual(posts("project-state"), []);
});

test("refresh posts the conventions in the same string form as the field", async t => {
  let conventions: unknown = "already\na string";
  const { panel, page } = await open(t, async () => client({ settings: async () => ({ ...settings, conventions }) }));
  for (const [incoming, expected] of [["already\na string", "already\na string"], [null, ""], [42, "42"]] as const) {
    conventions = incoming;
    await panel.refresh();
    page.drain();
    assert.equal(page.read("conventions"), expected);
  }
});

test("a smart-field save patches its setting and a frame between blur and reply preserves the typed text", async t => {
  const typed = "What does this calculation establish?";
  const writing = deferred<void>();
  const written = deferred<void>();
  let effective = settings;
  const fake = client({
    settings: async () => effective,
    patchSetting: async (path, value) => {
      assert.deepEqual([path, value], ["research_question", typed]);
      writing.resolve();
      await written.promise;
      effective = { ...settings, research_question: typed };
      return {};
    },
  });
  const { panel, page } = await open(t, async () => fake);
  const input = page.input("research_question");
  page.edit("research_question", typed);
  assert.deepEqual(page.sent, [{
    type: "smartfield:save", fieldId: "research_question", value: typed, baseRevision: null,
  }]);

  const save = page.receive(page.sent[0]);
  await writing.promise;
  await panel.refresh();
  page.drain();
  assert.equal(posts("smartfield:saved").length, 0);
  assert.equal(page.row("research_question").querySelector(".op-sf-view")!.textContent, typed);

  written.resolve();
  await save;
  page.drain();
  assert.deepEqual(posts("smartfield:saved"), [{ type: "smartfield:saved", fieldId: "research_question", revision: null }]);
  assert.deepEqual(posts("project-state").at(-1)?.fields, { ...effective, conventions: "first\nsecond" });
  assert.equal(page.input("research_question"), input);
  assert.equal(page.row("research_question").querySelector(".op-sf-view")!.textContent, typed);
});

test("a save without a client reports the disconnect under its field", async t => {
  let connected = true;
  const { page } = await open(t, async () => connected ? client() : undefined);
  connected = false;
  page.edit("conventions", "new convention");
  await page.receive(page.sent.at(-1));
  page.drain();
  assert.equal(page.row("conventions").querySelector(".op-sf-status")!.textContent,
    "OpenPhysics engine is not connected — the change was not saved.");
});

test("a refused save shows the error under its field and refreshes", async t => {
  const fake = client({ patchSetting: async () => { throw new Error("Write refused"); } });
  const { page } = await open(t, async () => fake);
  page.edit("conventions", "new convention");
  await page.receive(page.sent.at(-1));
  page.drain();
  assert.equal(page.row("conventions").querySelector(".op-sf-status")!.textContent, "Write refused");
  assert.equal(posts("project-state").length, 2);
});

test("a client lookup failure replies to the field, refreshes, and allows another save", async t => {
  let failLookup = false;
  const writes: unknown[][] = [];
  const fake = client({
    patchSetting: async (...args) => { writes.push(args); return {}; },
  });
  const { page, logs } = await open(t, async () => {
    if (failLookup) {
      failLookup = false;
      throw new Error("engine discovery failed");
    }
    return fake;
  });
  failLookup = true;
  page.edit("conventions", "first draft");
  await page.receive(page.sent.at(-1));
  page.drain();
  assert.equal(page.row("conventions").querySelector(".op-sf-status")!.textContent, "engine discovery failed");
  assert.deepEqual(logs, ["OpenPhysics project-content save failed: engine discovery failed"]);
  assert.deepEqual(writes, []);
  assert.equal(posts("project-state").length, 2);

  page.edit("conventions", "second draft");
  await page.receive(page.sent.at(-1));
  page.drain();
  assert.deepEqual(writes, [["conventions", "second draft"]]);
  assert.equal(posts("smartfield:saved").length, 1);
});

for (const timing of ["before the save", "during the write"] as const) {
  test(`a read begun ${timing} cannot publish old text after the saved reply`, async t => {
    const entered = deferred<void>();
    const stale = deferred<Settings>();
    const writing = deferred<void>();
    const written = deferred<void>();
    const typed = "What is the updated result?";
    let read = async (): Promise<Settings> => settings;
    const fake = client({
      settings: () => read(),
      patchSetting: async () => {
        writing.resolve();
        await written.promise;
        return {};
      },
    });
    const { panel, page } = await open(t, async () => fake);
    const startStaleRead = async () => {
      read = () => { entered.resolve(); return stale.promise; };
      await panel.refresh();
    };
    let earlierRefresh: Promise<void>;
    if (timing === "before the save") {
      earlierRefresh = startStaleRead();
      await entered.promise;
    }
    page.edit("research_question", typed);
    const save = page.receive(page.sent.at(-1));
    await writing.promise;
    if (timing === "during the write") {
      earlierRefresh = startStaleRead();
      await entered.promise;
    }
    // Keep the post-write refresh pending to verify it acquires publication
    // authority synchronously with the reply, before that read returns.
    const fresh = deferred<Settings>();
    read = () => fresh.promise;
    written.resolve();
    await new Promise<void>(resolve => setImmediate(resolve));
    assert.equal(posts("smartfield:saved").length, 1);
    page.drain();
    stale.resolve(settings);
    await earlierRefresh!;
    page.drain();
    assert.equal(posts("project-state").length, 1);
    assert.equal(page.row("research_question").querySelector(".op-sf-view")!.textContent, typed);
    fresh.resolve({ ...settings, research_question: typed });
    await save;
    assert.equal(posts("project-state").length, 2);
  });
}

test("the save request fences reads already in flight before the write returns", async t => {
  const entered = deferred<void>();
  const stale = deferred<Settings>();
  const written = deferred<void>();
  let read = async (): Promise<Settings> => settings;
  const fake = client({
    settings: () => read(),
    patchSetting: async () => { await written.promise; return {}; },
  });
  const { panel, page } = await open(t, async () => fake);
  read = () => { entered.resolve(); return stale.promise; };
  const refresh = panel.refresh();
  await entered.promise;
  page.edit("conventions", "new convention");
  const save = page.receive(page.sent.at(-1));
  stale.resolve(settings);
  await refresh;
  assert.equal(posts("project-state").length, 1);
  assert.equal(posts("smartfield:saved").length, 0);
  written.resolve();
  await save;
});

test("a failed action logs and shows the Project page notification", async t => {
  let acquisitions = 0;
  const fake = client({ patchSetting: async () => ({}) });
  const { page, logs } = await open(t, async () => {
    if (++acquisitions === 3) { throw new Error("engine discovery failed"); }
    return fake;
  });
  await page.receive({ type: "smartfield:save", fieldId: "conventions", value: "test", baseRevision: null });
  const message = "OpenPhysics project page action failed: engine discovery failed";
  assert.deepEqual(logs, [message]);
  assert.deepEqual(recorded.showErrorMessage, [[message]]);
});

for (const patchFails of [false, true]) {
  test(`Accept waits for the save flushed by blur even when the save ${patchFails ? "fails" : "succeeds"}`, async t => {
    const writing = deferred<void>();
    const written = deferred<void>();
    const calls: string[] = [];
    const typed = "My draft";
    const accepted = "What did the agent propose?";
    let question = settings.research_question;
    const fake = client({
      settings: async () => ({ ...settings, research_question: question }),
      getPendingConfigEdit: async () => pending({ research_question: accepted }),
      patchSetting: async (path, value) => {
        assert.deepEqual([path, value], ["research_question", typed]);
        calls.push("patch");
        writing.resolve();
        await written.promise;
        if (patchFails) { throw new Error("Write refused"); }
        question = String(value);
        return {};
      },
      resolvePendingConfigEdit: async (accept, token, paths) => {
        assert.deepEqual([accept, token, paths], [true, "shown", ["research_question"]]);
        calls.push("resolve");
        question = accepted;
        return { ok: true };
      },
    });
    const { page } = await open(t, async () => fake);
    page.type("research_question", typed);
    page.buttons()[0].focus();
    const save = page.receive(page.sent.at(-1));
    await writing.promise;
    page.buttons()[0].click();
    assert.ok(page.buttons().every(button => button.disabled));
    assert.deepEqual(page.sent.map(message => message.type), ["smartfield:save"]);

    written.resolve();
    await save;
    page.drain();
    const decision = page.sent.at(-1)!;
    assert.equal(decision.type, "resolve-pending-edit");
    await page.receive(decision);
    assert.deepEqual(calls, ["patch", "resolve"]);
    assert.equal(question, accepted);
    if (!patchFails) {
      page.drain();
      assert.equal(page.read("research_question"), accepted);
    }
  });
}

for (const firstFails of [false, true]) {
  test(`Accept drains edits made during a pause save that ${firstFails ? "fails" : "succeeds"}`, async t => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const firstAnswer = deferred<void>();
    const secondAnswer = deferred<void>();
    const first = "First draft";
    const second = "More text while saving";
    const accepted = "Agent's research question";
    const calls: string[] = [];
    let question = settings.research_question;
    const fake = client({
      settings: async () => ({ ...settings, research_question: question }),
      getPendingConfigEdit: async () => pending({ research_question: accepted }),
      patchSetting: async (path, value) => {
        assert.equal(path, "research_question");
        calls.push(String(value));
        if (value === first) {
          await firstAnswer.promise;
          if (firstFails) { throw new Error("Write refused"); }
        } else {
          assert.equal(value, second);
          await secondAnswer.promise;
        }
        question = String(value);
        return {};
      },
      resolvePendingConfigEdit: async (accept, token, paths) => {
        assert.deepEqual([accept, token, paths], [true, "shown", ["research_question"]]);
        calls.push("accept");
        question = accepted;
        return { ok: true };
      },
    });
    const { page } = await open(t, async () => fake);
    page.type("research_question", first);
    t.mock.timers.tick(1500);
    const savingFirst = page.receive(page.sent[0]);
    page.type("research_question", second);
    page.buttons()[0].focus();
    page.buttons()[0].click();
    assert.deepEqual(page.sent.map(message => message.type), ["smartfield:save"]);
    assert.ok(page.buttons().every(button => button.disabled));

    firstAnswer.resolve();
    await savingFirst;
    page.drain();
    assert.deepEqual(page.sent.map(message => message.type), ["smartfield:save", "smartfield:save"]);
    assert.equal(page.sent[1].value, second);
    assert.ok(page.buttons().every(button => button.disabled));

    const savingSecond = page.receive(page.sent[1]);
    secondAnswer.resolve();
    await savingSecond;
    page.drain();
    assert.deepEqual(page.sent.map(message => message.type), ["smartfield:save", "smartfield:save", "resolve-pending-edit"]);
    await page.receive(page.sent[2]);
    assert.deepEqual(calls, [first, second, "accept"]);
    assert.equal(question, accepted);
    page.drain();
    assert.equal(page.read("research_question"), accepted);
  });
}

test("Reject posts immediately when its field has no outstanding edits", async t => {
  const { page } = await open(t, async () => client({
    getPendingConfigEdit: async () => pending({ research_question: "New question", conventions: ["New convention"] }),
  }));
  page.edit("research_question", "Unrelated draft");
  assert.equal(page.sent[0].type, "smartfield:save");
  page.block("conventions").querySelectorAll("button")[1].click();
  assert.deepEqual(page.sent.map(message => message.type), ["smartfield:save", "resolve-pending-edit"]);
  assert.deepEqual(page.sent[1].paths, ["conventions"]);
  assert.equal(page.sent[1].accept, false);
  assert.ok(page.buttons().every(button => button.disabled));
});

test("a save made after Accept waits for the resolve to return", async t => {
  const resolving = deferred<void>();
  const resolved = deferred<void>();
  const calls: string[] = [];
  let question = settings.research_question;
  const fake = client({
    settings: async () => ({ ...settings, research_question: question }),
    getPendingConfigEdit: async () => pending({ research_question: "Agent question" }),
    resolvePendingConfigEdit: async () => {
      calls.push("resolve");
      resolving.resolve();
      await resolved.promise;
      question = "Agent question";
      return { ok: true };
    },
    patchSetting: async (path, value) => {
      assert.deepEqual([path, value], ["research_question", "My later edit"]);
      calls.push("patch");
      question = String(value);
      return {};
    },
  });
  const { page } = await open(t, async () => fake);
  const accept = page.resolve(0);
  await resolving.promise;
  page.edit("research_question", "My later edit");
  const save = page.receive(page.sent.at(-1));
  await new Promise<void>(resolve => setImmediate(resolve));
  assert.deepEqual(calls, ["resolve"]);

  resolved.resolve();
  await Promise.all([accept.done, save]);
  page.drain();
  assert.deepEqual(calls, ["resolve", "patch"]);
  assert.equal(page.read("research_question"), "My later edit");
});

test("a clean focused field takes the newest outside value on blur without another frame", async t => {
  let question = settings.research_question;
  const fake = client({ settings: async () => ({ ...settings, research_question: question }) });
  const { panel, page } = await open(t, async () => fake);
  const input = page.focus("research_question");
  for (const outside of ["An earlier update?", "The latest update?"]) {
    question = outside;
    await panel.refresh();
    page.drain();
    assert.equal(input.value, settings.research_question);
  }
  input.blur();
  await Promise.resolve();
  assert.equal(page.read("research_question"), question);
  assert.deepEqual(page.sent, []);
});

test("a pause saves a focused field and blur adopts the following frame's stored conventions", async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let effective = settings;
  const fake = client({
    settings: async () => effective,
    patchSetting: async (path, value) => {
      assert.deepEqual([path, value], ["conventions", "- new convention"]);
      effective = { ...settings, conventions: ["new convention"] };
      return {};
    },
  });
  const { page } = await open(t, async () => fake);
  const input = page.type("conventions", "- new convention");
  t.mock.timers.tick(1499);
  assert.deepEqual(page.sent, []);
  t.mock.timers.tick(1);
  assert.equal(page.doc.activeElement, input);
  assert.deepEqual(page.sent, [{
    type: "smartfield:save", fieldId: "conventions", value: "- new convention", baseRevision: null,
  }]);

  await page.receive(page.sent[0]);
  page.drain();
  assert.equal(input.value, "- new convention");
  input.blur();
  await Promise.resolve();
  assert.equal(page.read("conventions"), "new convention");
  assert.equal(page.sent.length, 1);
});

test("a saved reply offers the engine's normalized value before the post-write refresh returns", async t => {
  const reading = deferred<void>();
  const read = deferred<Settings>();
  let writeReturned = false;
  const fake = client({
    settings: async () => {
      if (!writeReturned) { return settings; }
      reading.resolve();
      return read.promise;
    },
    patchSetting: async () => {
      writeReturned = true;
      return { effective: { ...settings, conventions: ["$x$ has unit length"] } };
    },
  });
  const { page } = await open(t, async () => fake);
  page.edit("conventions", "- $x$ has unit length");
  const save = page.receive(page.sent.at(-1));
  await reading.promise;
  page.drain();
  assert.equal(posts("project-state").length, 1);
  assert.equal(page.read("conventions"), "$x$ has unit length");
  assert.deepEqual(mathSources(page.row("conventions")), ["x"]);
  read.resolve({ ...settings, conventions: ["$x$ has unit length"] });
  await save;
});

test("an unsaved draft keeps its text across save replies, blur, and resolve-ended", async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let effective = settings;
  const fake = client({
    settings: async () => effective,
    getPendingConfigEdit: async () => pending({ research_question: "Agent question" }),
    patchSetting: async () => {
      effective = { ...settings, conventions: ["stored first draft"] };
      return { effective };
    },
    resolvePendingConfigEdit: async () => ({ ok: false, errors: ["Edit changed."] }),
  });
  const { page } = await open(t, async () => fake);
  page.type("conventions", "first draft");
  t.mock.timers.tick(1500);
  const firstSave = page.sent.at(-1)!;
  const input = page.type("conventions", "unsaved draft");
  await page.receive(firstSave);
  page.drain();
  assert.equal(input.value, "unsaved draft");
  assert.equal(page.sent.at(-1)?.value, "unsaved draft");

  input.blur();
  await Promise.resolve();
  assert.equal(page.row("conventions").querySelector(".op-sf-view")!.textContent, "unsaved draft");

  const resolve = page.resolve(1);
  await resolve.done;
  page.drain();
  assert.equal(page.read("conventions"), "unsaved draft");
  assert.equal(page.buttons()[1].disabled, false);
});

test("the two proposals render beside their fields with math and literal markup", async t => {
  const markup = "<img src=x>";
  let edit = pending({
    research_question: markup + " and $x$?\nAnother line",
    conventions: "- first\n* $y$\n\n• last",
    "workflow.max_rounds": 2,
  });
  const { panel, page } = await open(t, async () => client({ getPendingConfigEdit: async () => edit }));
  const question = page.block("research_question");
  const conventions = page.block("conventions");
  assert.equal(question.closest("[data-path]"), page.row("research_question"));
  assert.equal(conventions.closest("[data-path]"), page.row("conventions"));
  assert.equal(question.firstElementChild!.textContent, "An agent proposes this research question. Not in effect until you accept.");
  assert.equal(conventions.firstElementChild!.textContent, "An agent proposes these conventions. Not in effect until you accept.");
  assert.equal(question.querySelector("img"), null);
  assert.match(question.querySelector(".pending-edit-value")!.textContent!, /^<img src=x> and x\?\nAnother line$/);
  assert.deepEqual(mathSources(question), ["x"]);
  const values = () => [...page.block("conventions").querySelectorAll(".pending-edit-value")].map(el => el.textContent);
  assert.deepEqual(values(), ["first", "y", "last"]);
  assert.deepEqual(mathSources(conventions), ["y"]);
  assert.deepEqual(page.buttons().map(button => button.textContent), ["Accept", "Reject", "Accept", "Reject"]);
  assert.equal(page.doc.querySelector("[data-staged-name='workflow.max_rounds']"), null);
  edit = pending({ conventions: [] }, "new");
  await panel.refresh();
  page.drain();
  assert.deepEqual(values(), ["(not set)"]);
  assert.equal(page.block("research_question"), null);
});

test("Accept and Reject send the shown token and served key, then refresh; a quoted key displays by name", async t => {
  let edit = pending({ [quotedQuestion]: "What changed?", '"conventions"': ["first"] });
  const calls: unknown[][] = [];
  const { page } = await open(t, async () => client({
    getPendingConfigEdit: async () => edit,
    resolvePendingConfigEdit: async (accept, token, paths) => {
      calls.push([accept, token, paths]);
      edit = accept ? pending({ '"conventions"': ["first"] }, "remaining") : pending({}, "empty");
      return { ok: true };
    },
  }));
  assert.equal(page.block("research_question").dataset.stagedKey, quotedQuestion);
  const accept = page.resolve(0);
  assert.deepEqual(accept.message, {
    type: "resolve-pending-edit", accept: true, editToken: "shown", paths: [quotedQuestion], requestId: accept.message.requestId,
  });
  await accept.done;
  page.drain();
  assert.equal(page.block("research_question"), null);
  const reject = page.resolve(1);
  assert.deepEqual(reject.message, {
    type: "resolve-pending-edit", accept: false, editToken: "remaining", paths: ['"conventions"'], requestId: reject.message.requestId,
  });
  await reject.done;
  page.drain();
  assert.equal(page.buttons().length, 0);
  assert.deepEqual(calls, [[true, "shown", [quotedQuestion]], [false, "remaining", ['"conventions"']]]);
  assert.equal(posts("project-state").length, 3);
  assert.deepEqual(posts("resolve-ended"), [
    { type: "resolve-ended", requestId: accept.message.requestId },
    { type: "resolve-ended", requestId: reject.message.requestId },
  ]);
});

test("refused acceptance and rejection show the exact warnings and release the lock after refresh", async t => {
  const { page } = await open(t, async () => client({
    getPendingConfigEdit: async () => pending({ conventions: [] }),
    resolvePendingConfigEdit: async () => ({ ok: false, errors: ["Edit changed.", "Read it again."] }),
  }));
  for (const index of [0, 1]) {
    page.buttons()[index].click();
    await page.receive(page.sent.at(-1));
    assert.equal(page.view.__posts.at(-1).type, "resolve-ended");
    page.drain();
    assert.ok(page.buttons().every(button => !button.disabled));
  }
  assert.deepEqual(recorded.showWarningMessage, [
    ["Could not apply the proposed change: Edit changed.; Read it again."],
    ["Could not reject the proposed change: Edit changed.; Read it again."],
  ]);
  assert.equal(posts("project-state").length, 3);
});

test("a thrown resolve is logged, refreshes the page and releases the lock", async t => {
  const { page, logs } = await open(t, async () => client({
    getPendingConfigEdit: async () => pending({ conventions: [] }),
    resolvePendingConfigEdit: async () => { throw new Error("connection closed"); },
  }));
  page.buttons()[1].click();
  await page.receive(page.sent.at(-1));
  page.drain();
  assert.ok(page.buttons().every(button => !button.disabled));
  assert.deepEqual(logs, ["OpenPhysics pending-edit resolve failed: connection closed"]);
  assert.deepEqual(recorded.showErrorMessage, []);
  assert.deepEqual(recorded.showWarningMessage, []);
  assert.equal(posts("project-state").length, 2);
});

test("the lock survives redraws and only the current request can finish it after a token change", async t => {
  let edit = pending({ research_question: "Question", conventions: ["first"] });
  const firstStarted = deferred<void>();
  const secondStarted = deferred<void>();
  const finishFirst = deferred<void>();
  const finishSecond = deferred<void>();
  const fake = client({
    getPendingConfigEdit: async () => edit,
    resolvePendingConfigEdit: async (_accept, token) => {
      if (token === "shown") {
        firstStarted.resolve();
        await finishFirst.promise;
      } else {
        assert.equal(token, "changed");
        secondStarted.resolve();
        await finishSecond.promise;
      }
      return { ok: true };
    },
  });
  const { panel, page } = await open(t, async () => fake);
  const question = page.block("research_question");
  const conventions = page.block("conventions");
  const first = page.resolve(0);
  await firstStarted.promise;
  assert.deepEqual(page.buttons().map(button => button.disabled), [true, true, true, true]);
  page.buttons()[3].click();
  assert.equal(page.sent.length, 1);

  edit = pending({ research_question: "Question", conventions: ["second"] });
  await panel.refresh();
  page.drain();
  assert.equal(page.block("research_question"), question);
  assert.notEqual(page.block("conventions"), conventions);
  assert.deepEqual(page.buttons().map(button => button.disabled), [true, true, true, true]);

  edit = pending({ research_question: "Question", conventions: ["second"] }, "changed");
  await panel.refresh();
  page.drain();
  assert.deepEqual(page.buttons().map(button => button.disabled), [false, false, false, false]);
  const second = page.resolve(3);
  assert.notEqual(first.message.requestId, second.message.requestId);
  const buttons = page.buttons();

  finishFirst.resolve();
  await first.done;
  await secondStarted.promise;
  assert.deepEqual(posts("resolve-ended"), [{ type: "resolve-ended", requestId: first.message.requestId }]);
  page.drain();
  page.deliver({ type: "resolve-ended" });
  assert.deepEqual(buttons.map(button => button.disabled), [true, true, true, true]);
  buttons[0].click();
  assert.equal(page.sent.length, 2);

  finishSecond.resolve();
  await second.done;
  assert.deepEqual(posts("resolve-ended").at(-1), { type: "resolve-ended", requestId: second.message.requestId });
  page.drain();
  assert.deepEqual(page.buttons(), buttons);
  assert.deepEqual(buttons.map(button => button.disabled), [false, false, false, false]);
});

test("an ended message from a disposed page cannot unlock a resolve on a reopened page", async t => {
  const started = deferred<void>();
  const finishOld = deferred<void>();
  const finishNew = deferred<void>();
  let calls = 0;
  const fake = client({
    getPendingConfigEdit: async () => pending({ conventions: ["one"] }),
    resolvePendingConfigEdit: async () => {
      if (++calls === 1) {
        started.resolve();
        await finishOld.promise;
      } else {
        await finishNew.promise;
      }
      return { ok: true };
    },
  });
  const { panel, page: oldPage } = await open(t, async () => fake);
  const old = oldPage.resolve(0);
  await started.promise;
  const oldPosts = oldPage.view.__posts.length;
  oldPage.view.dispose();

  await panel.open();
  const page = mount(t);
  await page.receive(page.sent.shift());
  page.drain();
  const active = page.resolve(0);
  assert.notEqual(active.message.requestId, old.message.requestId);

  finishOld.resolve();
  await old.done;
  assert.equal(oldPage.view.__posts.length, oldPosts);
  assert.deepEqual(posts("resolve-ended"), [{ type: "resolve-ended", requestId: old.message.requestId }]);
  page.drain();
  assert.ok(page.buttons().every(button => button.disabled));

  finishNew.resolve();
  await active.done;
  page.drain();
  assert.ok(page.buttons().every(button => !button.disabled));
});

test("disconnection and invalid resolve messages always answer resolve-ended", async t => {
  let connected = true;
  const { page } = await open(t, async () => connected
    ? client({ getPendingConfigEdit: async () => pending({ conventions: [] }) })
    : undefined);
  connected = false;
  const resolve = page.resolve(0);
  await resolve.done;
  assert.deepEqual(posts("resolve-ended"), [{ type: "resolve-ended", requestId: resolve.message.requestId }]);
  page.drain();
  assert.equal(page.buttons()[0].disabled, false);

  connected = true;
  for (const paths of [undefined, [], [14], ["workflow.max_rounds"], ["conventions", "staff"], "conventions"]) {
    await page.receive({ type: "resolve-pending-edit", accept: false, editToken: "shown", paths });
    assert.equal(page.view.__posts.at(-1).type, "resolve-ended");
  }
  assert.equal(posts("resolve-ended").length, 7);
  assert.equal(posts("project-state").length, 1);
  assert.deepEqual(recorded.showWarningMessage, []);
  assert.deepEqual(recorded.showErrorMessage, []);
});

test("a resolve with an invalid token sends no write or warning and still answers resolve-ended", async t => {
  const calls: unknown[][] = [];
  const { page } = await open(t, async () => client({
    resolvePendingConfigEdit: async (...args) => { calls.push(args); return { ok: true }; },
  }));
  const invalid = [undefined, null, "", 42];
  for (const [index, editToken] of invalid.entries()) {
    const requestId = `invalid-${index}`;
    await page.receive({ type: "resolve-pending-edit", accept: false, editToken, paths: ["conventions"], requestId });
    assert.deepEqual(posts("resolve-ended").at(-1), { type: "resolve-ended", requestId });
  }
  assert.deepEqual(calls, []);
  assert.equal(posts("project-state").length, 1);
  assert.deepEqual(recorded.showWarningMessage, []);
});

test("an equal frame preserves field and proposal nodes, and a pending-only frame waits for the fields", async t => {
  const { page } = await open(t, async () => client({
    getPendingConfigEdit: async () => pending({ conventions: ["first"] }),
  }));
  const frame = posts("project-state")[0];
  const conventions = page.block("conventions");
  const field = page.input("conventions");
  const rendered = page.row("conventions").querySelector(".op-sf-view")!.firstChild;
  page.deliver(frame);
  assert.equal(page.block("conventions"), conventions);
  assert.equal(page.input("conventions"), field);
  assert.equal(page.row("conventions").querySelector(".op-sf-view")!.firstChild, rendered);

  const cold = mount(t);
  cold.deliver({ type: "project-state", stagedSettings: frame.stagedSettings });
  assert.equal(cold.doc.querySelector<HTMLElement>("#loading")!.hidden, false);
  assert.equal(cold.doc.querySelectorAll("textarea").length, 0);
  assert.equal(cold.block("conventions"), null);
  cold.deliver({ type: "project-state", fields: frame.fields });
  assert.equal(cold.block("conventions").textContent, conventions.textContent);
});

test("a failed read logs the settings failure, publishing only successful reads and preserving the other half", async t => {
  let existing = settings;
  let settingsFails = false;
  let pendingFails = false;
  let edit = pending({ conventions: ["first"] });
  const fake = client({
    settings: async () => {
      if (settingsFails) { throw new Error("settings timeout"); }
      return existing;
    },
    getPendingConfigEdit: async () => {
      if (pendingFails) { throw new Error("pending timeout"); }
      return edit;
    },
  });
  const { panel, page, logs } = await open(t, async () => fake);
  const unchanged = posts("project-state")[0];
  settingsFails = pendingFails = true;
  await panel.refresh();
  page.drain();
  assert.deepEqual(posts("project-state"), [unchanged]);
  assert.equal(page.read("research_question"), settings.research_question);
  assert.deepEqual(logs, ["OpenPhysics project page read failed: settings timeout"]);

  pendingFails = false;
  edit = pending({ research_question: "What now?" }, "new");
  await panel.refresh();
  page.drain();
  assert.equal("fields" in posts("project-state").at(-1)!, false);
  const block = page.block("research_question");
  assert.ok(block);
  assert.equal(page.read("research_question"), settings.research_question);

  settingsFails = false;
  pendingFails = true;
  existing = { ...settings, research_question: "What was measured?" };
  await panel.refresh();
  page.drain();
  assert.equal("stagedSettings" in posts("project-state").at(-1)!, false);
  assert.equal(page.block("research_question"), block);
  assert.equal(page.read("research_question"), existing.research_question);
});

test("open scrolls to the named field on first draw and immediately on a warm page", async t => {
  let answer = deferred<Settings>();
  const { panel } = createPanel(async () => client({ settings: () => answer.promise }));
  const opening = panel.open("conventions");
  const page = mount(t);
  const scrolls: string[] = [];
  page.row("conventions").scrollIntoView = () => scrolls.push("conventions");
  await page.receive({ type: "ready" });
  page.drain();
  assert.deepEqual(scrolls, []);
  assert.deepEqual(posts("focus-field"), [{ type: "focus-field", name: "conventions" }]);
  answer.resolve(settings);
  await opening;
  page.drain();
  assert.deepEqual(scrolls, ["conventions"]);

  answer = deferred<Settings>();
  const reopening = panel.open("conventions");
  page.drain();
  assert.equal(posts("project-state").length, 1);
  assert.deepEqual(scrolls, ["conventions", "conventions"]);
  assert.equal(page.doc.activeElement, page.doc.body);
  answer.resolve(settings);
  await reopening;
  page.drain();
  assert.deepEqual(scrolls, ["conventions", "conventions"]);
});

test("a refresh finishing after dispose or reopen never posts its old frame", async t => {
  const entered = deferred<void>();
  const late = deferred<Settings>();
  let read = async (): Promise<Settings> => settings;
  const { panel, page } = await open(t, async () => client({ settings: () => read() }));
  read = () => { entered.resolve(); return late.promise; };
  const refresh = panel.refresh();
  await entered.promise;
  page.view.dispose();
  read = async () => settings;
  await panel.open();
  const reopened = recorded.webviewPanels.at(-1)!;
  await reopened.__receive({ type: "ready" });
  late.resolve({ ...settings, research_question: "Stale question" });
  await refresh;
  assert.equal(page.view.__posts.length, 1);
  assert.equal(reopened.__posts.length, 1);
  assert.deepEqual(reopened.__posts[0].fields, { ...settings, conventions: "first\nsecond" });
});
