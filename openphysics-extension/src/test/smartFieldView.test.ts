import test, { type TestContext } from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";

import { smartFieldStyles } from "../smartFieldView";
import { createSmartField } from "../webview/smartfield/runtime";
import { installSmartFieldRuntime } from "./smartFieldRuntime";

function realm(): JSDOM {
  return new JSDOM("<!doctype html><html><body></body></html>");
}

test("the bundle entry's install step registers the documented window surface", () => {
  const dom = realm();
  installSmartFieldRuntime(dom);
  const sf = (dom.window as unknown as Record<string, any>).OPSmartField;
  assert.equal(typeof sf, "object");
  for (const fn of ["init", "mount", "flush", "unmount", "applyMessage", "reset", "isEditing", "renderTexInto", "renderReaderInto", "setReferences", "setLiterature"]) {
    assert.equal(typeof sf[fn], "function", `OPSmartField.${fn} should be a function`);
  }
});

function editableField(t: TestContext) {
  const dom = realm();
  t.after(() => dom.window.close());
  const sf = createSmartField(dom.window as unknown as Window);
  const posts: unknown[] = [];
  sf.init({ postMessage: (message) => posts.push(message) });
  const el = dom.window.document.createElement("div");
  dom.window.document.body.appendChild(el);
  const fieldId = "node:X:content";
  const handle = sf.mount(el, { fieldId, value: "original", revision: 1, debounceMs: 60_000 });
  const editor = el.querySelector<HTMLInputElement>(".op-sf-input")!;
  return {
    sf, posts, el, fieldId, handle, editor,
    input(value: string) {
      handle.focus();
      editor.value = value;
      editor.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    },
    escape() {
      editor.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    },
  };
}

test("save acknowledgements flush newer text against the acknowledged revision", (t) => {
  const { sf, posts, fieldId, handle, editor, input } = editableField(t);
  input("first edit");
  sf.flush();
  input("newer edit");
  editor.blur();
  assert.equal(posts.length, 1, "only one write may be in flight");
  assert.equal(handle.hasPendingChanges(), true);
  assert.equal(handle.setValueIfClean("stale host snapshot", 1), false);

  sf.applyMessage({ type: "smartfield:saved", fieldId, revision: 2 });
  assert.deepEqual(posts, [
    { type: "smartfield:save", fieldId, value: "first edit", baseRevision: 1 },
    { type: "smartfield:save", fieldId, value: "newer edit", baseRevision: 2 },
  ]);
  assert.equal(handle.value, "newer edit");
  assert.equal(handle.hasPendingChanges(), true);
  sf.applyMessage({ type: "smartfield:saved", fieldId, revision: 3 });
  assert.equal(handle.hasPendingChanges(), false);
  assert.equal(handle.setValueIfClean("host refresh", 3), true);
});

test("Escape cancels text typed after an in-flight write without reverting that write", (t) => {
  const { sf, posts, fieldId, handle, el, input, escape } = editableField(t);
  input("");
  sf.flush();
  input("discard this newer edit");
  escape();
  assert.equal(handle.value, "", "even an empty submitted value remains the baseline");
  assert.equal(sf.isEditing(), false);
  assert.equal(handle.hasPendingChanges(), true);
  assert.equal(el.querySelector(".op-sf-status")?.textContent, "Saving…");

  sf.applyMessage({ type: "smartfield:saved", fieldId, revision: 2 });
  assert.equal(posts.length, 1, "Escape must not write the old committed value back");
  assert.equal(handle.value, "");
  assert.equal(handle.hasPendingChanges(), false);
});

test("a failed in-flight write stays pending after Escape and retries explicitly", (t) => {
  const { sf, posts, fieldId, handle, el, input, escape } = editableField(t);
  input("keep this edit");
  sf.flush();
  escape();
  sf.applyMessage({ type: "smartfield:error", fieldId, message: "Disk unavailable" });
  handle.focus();
  escape();
  assert.equal(handle.value, "keep this edit");
  assert.equal(handle.hasPendingChanges(), true);
  assert.equal(handle.setValueIfClean("host refresh", 2), false);
  assert.equal(el.querySelector(".op-sf-status")?.textContent, "Disk unavailable");
  assert.equal(el.classList.contains("op-sf--error"), true);
  assert.equal(posts.length, 1, "closing an error must not silently retry it");

  sf.flush();
  assert.deepEqual(posts[1], { type: "smartfield:save", fieldId, value: "keep this edit", baseRevision: 1 });
  sf.applyMessage({ type: "smartfield:saved", fieldId, revision: 2 });
  assert.equal(handle.hasPendingChanges(), false);
});

test("a failed write preserves newer input for the next retry", (t) => {
  const { sf, posts, fieldId, handle, input, escape } = editableField(t);
  input("submitted edit");
  sf.flush();
  input("newer edit");
  sf.applyMessage({ type: "smartfield:error", fieldId, message: "Save failed" });
  escape();
  assert.equal(handle.value, "newer edit");
  assert.equal(handle.hasPendingChanges(), true);
  sf.flush();
  assert.deepEqual(posts[1], { type: "smartfield:save", fieldId, value: "newer edit", baseRevision: 1 });
});

test("pending and displayed conflicts preserve local input until explicitly resolved", (t) => {
  const { sf, posts, fieldId, handle, el, input, escape } = editableField(t);
  input("my edit");
  sf.flush();
  sf.applyMessage({ type: "smartfield:conflict", fieldId, serverValue: "their edit", serverRevision: 2 });
  assert.equal(handle.hasPendingChanges(), true);
  assert.equal(handle.setValueIfClean("host refresh", 2), false);
  escape();
  assert.equal(handle.value, "my edit");
  assert.equal(el.classList.contains("op-sf--conflict"), true);
  assert.equal(handle.hasPendingChanges(), true);
  assert.equal(handle.setValueIfClean("host refresh", 2), false);
  sf.flush();
  assert.equal(posts.length, 1, "a displayed conflict must block automatic writes");

  const overwrite = [...el.querySelectorAll("button")].find((button) => button.textContent === "Overwrite")!;
  overwrite.click();
  assert.deepEqual(posts[1], { type: "smartfield:save", fieldId, value: "my edit", baseRevision: 2 });
  sf.applyMessage({ type: "smartfield:saved", fieldId, revision: 3 });
  assert.equal(handle.hasPendingChanges(), false);
});

test("clean detached fields can unmount without consuming later updates", (t) => {
  const { sf, fieldId, handle, el } = editableField(t);
  assert.equal(handle.hasPendingChanges(), false);
  handle.focus();
  assert.equal(handle.hasPendingChanges(), true, "an open editor must survive navigation even before typing");
  el.querySelector<HTMLInputElement>("input")!.blur();
  assert.equal(handle.hasPendingChanges(), false);
  el.remove();
  sf.unmount(fieldId);
  sf.applyMessage({ type: "smartfield:external", fieldId, value: "later update", revision: 2 });
  assert.equal(handle.value, "original");
});

test("an explicitly supplied math renderer overrides the window renderer, including null", (t) => {
  const dom = realm();
  t.after(() => dom.window.close());
  const win = dom.window as unknown as Window;
  const renderer = (name: string) => ({
    render: (_tex: string, element: HTMLElement) => {
      element.classList.add("test-math");
      element.textContent = name;
    },
  });
  (win as unknown as { katex: ReturnType<typeof renderer> }).katex = renderer("window");
  const el = dom.window.document.createElement("div");
  createSmartField(win, renderer("injected")).renderReaderInto(el, "$x$");
  assert.equal(el.querySelector(".test-math")?.textContent, "injected");
  createSmartField(win, null).renderReaderInto(el, "$x$");
  assert.equal(el.querySelector(".test-math"), null);
  createSmartField(win).renderReaderInto(el, "$x$");
  assert.equal(el.querySelector(".test-math")?.textContent, "window");
});

test("applyMessage gates strictly on the smartfield: namespace", () => {
  const sf = createSmartField(realm().window as unknown as Window);
  // foreign frames are declined so the consuming panel can handle them
  assert.equal(sf.applyMessage({ type: "targets_changed", revision: 3 }), false);
  assert.equal(sf.applyMessage(undefined), false);
  assert.equal(sf.applyMessage({}), false);
  // smartfield: frames are owned even when the field id is unknown (swallowed)
  assert.equal(sf.applyMessage({ type: "smartfield:saved", fieldId: "missing" }), true);
});

test("styles expose the state hooks the runtime toggles", () => {
  const css = smartFieldStyles();
  for (const hook of [
    ".op-sf-view",
    ".op-sf-cue",
    ".op-sf--editing",
    ".op-sf--conflict",
    ".op-sf-conflict",
    ".op-sf-diff",
    // the markdown-lite pass emits these; every smart-field host styles them
    ".md-code",
  ]) {
    assert.ok(css.includes(hook), `styles should define ${hook}`);
  }
});

test("a mounted field renders into the window it was handed", () => {
  const dom = realm();
  const sf = createSmartField(dom.window as unknown as Window);
  const el = dom.window.document.createElement("div");
  dom.window.document.body.appendChild(el);
  const handle = sf.mount(el as unknown as HTMLElement, {
    fieldId: "node:X:content",
    value: "the `sign` of $E = mc^2$ is **wrong**",
    kind: "tex",
    multiline: true,
  });
  assert.equal(handle.value, "the `sign` of $E = mc^2$ is **wrong**");
  const view = el.querySelector(".op-sf-view")!;
  assert.equal(view.ownerDocument, dom.window.document);
  assert.equal(view.querySelector("code.md-code")?.textContent, "sign");
  assert.equal(view.querySelector("strong")?.textContent, "wrong");
  // the editor keeps the raw value — markdown-lite is a display-only pass
  assert.equal(
    el.querySelector<HTMLTextAreaElement>("textarea.op-sf-input")!.value,
    "",
    "the editor is filled on edit entry, not at mount",
  );
  handle.focus();
  assert.equal(
    el.querySelector<HTMLTextAreaElement>("textarea.op-sf-input")!.value,
    "the `sign` of $E = mc^2$ is **wrong**",
  );
});

test("mount rejects a field with no id", () => {
  const dom = realm();
  const sf = createSmartField(dom.window as unknown as Window);
  const el = dom.window.document.createElement("div");
  assert.throws(
    () => sf.mount(el as unknown as HTMLElement, { fieldId: "" }),
    /opts\.fieldId is required/,
  );
});

test("a TeX reader reference reveals its exact graph label without entering edit mode", () => {
  const dom = realm();
  const sf = createSmartField(dom.window as unknown as Window);
  const posts: unknown[] = [];
  sf.init({ postMessage: (message) => posts.push(message) });
  sf.setReferences(["FEYNMAN_RADIATIVE_DATA", "draft:SOURCE_STAGE"]);
  const el = dom.window.document.createElement("div");
  dom.window.document.body.appendChild(el);
  const source = "See [radiative data](node:FEYNMAN_RADIATIVE_DATA) and [stage](draft:SOURCE_STAGE); [missing](node:NOT_FOUND).";
  const handle = sf.mount(el, { fieldId: "node:X:content", value: source, kind: "tex", multiline: true });

  const links = [...el.querySelectorAll<HTMLAnchorElement>("a[data-op-reference]")];
  assert.deepEqual(links.map((link) => link.dataset.opReference), ["FEYNMAN_RADIATIVE_DATA", "draft:SOURCE_STAGE"]);
  assert.ok(el.querySelector(".op-sf-view")!.textContent!.includes("[missing](node:NOT_FOUND)"));
  links[0].dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  assert.equal(sf.isEditing(), false, "Enter on a focused link must not open the editor");
  links[0].click();
  assert.equal(sf.isEditing(), false, "link clicks leave the passage open");
  assert.deepEqual(posts, [{ type: "reveal-reference", label: "FEYNMAN_RADIATIVE_DATA" }]);

  const prose = el.querySelector<HTMLElement>(".op-sf-view p")!;
  prose.click();
  assert.equal(sf.isEditing(), true, "clicking other prose still edits");
  assert.equal(handle.value, source, "the rendered reader never rewrites the source");
  assert.equal(el.querySelector<HTMLTextAreaElement>("textarea.op-sf-input")!.value, source);
});

test("plain fields keep reference syntax literal", () => {
  const dom = realm();
  const sf = createSmartField(dom.window as unknown as Window);
  sf.setReferences(["KNOWN"]);
  const el = dom.window.document.createElement("div");
  sf.mount(el, { fieldId: "plain", value: "[known](node:KNOWN)", kind: "plain" });
  assert.equal(el.querySelector(".op-sf-view")!.textContent, "[known](node:KNOWN)");
  assert.equal(el.querySelector("a"), null);
});

test("literature links preserve the exact citation and do not enter edit mode", () => {
  const dom = realm();
  const sf = createSmartField(dom.window as unknown as Window);
  const posts: unknown[] = [];
  sf.init({ postMessage: (message) => posts.push(message) });
  sf.setLiterature(["Sahoo:2018lxl"]);
  const el = dom.window.document.createElement("div");
  const citation = "Sahoo:2018lxl:main.tex:120:eq:2";
  const source = `[Sahoo **2018**, equation 2](${citation})`;
  sf.mount(el, { fieldId: "node:X:content", value: source, kind: "tex", multiline: true });
  const link = el.querySelector<HTMLAnchorElement>("a[data-op-literature]")!;
  link.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  link.querySelector<HTMLElement>("strong")!.click();
  assert.equal(sf.isEditing(), false);
  assert.deepEqual(posts, [{ type: "open-literature-reference", reference: citation }]);
  el.querySelector<HTMLElement>(".op-sf-view p")!.click();
  assert.equal(el.querySelector<HTMLTextAreaElement>("textarea")!.value, source);
});

test("updated graph labels refresh a displayed TeX field without changing its source", () => {
  const dom = realm();
  const sf = createSmartField(dom.window as unknown as Window);
  const el = dom.window.document.createElement("div");
  const source = "[stage](draft:STAGE)";
  const handle = sf.mount(el, { fieldId: "node:X:notes", value: source, kind: "tex" });
  assert.equal(el.querySelector("a[data-op-reference]"), null);
  sf.setReferences(["draft:STAGE"]);
  assert.equal(el.querySelector("a[data-op-reference]")?.textContent, "stage");
  sf.setReferences([]);
  assert.equal(el.querySelector("a[data-op-reference]"), null);
  assert.equal(handle.value, source);
});

test("the fragment API preserves a diff hunk's indentation and cut display math", () => {
  const dom = realm();
  const sf = createSmartField(dom.window as unknown as Window);
  const el = dom.window.document.createElement("span");
  const hunk = "$$\n  E = m";
  sf.renderTexInto(el, hunk);
  assert.equal(el.textContent, hunk);
  assert.equal(el.classList.contains("op-reader"), false);
  sf.renderTexInto(el, "  E = m");
  assert.equal(el.textContent, "  E = m");
  sf.renderReaderInto(el, "ordinary prose");
  assert.equal(el.classList.contains("op-reader"), true);
  sf.renderTexInto(el, "  E = m");
  assert.equal(el.classList.contains("op-reader"), false);
});
