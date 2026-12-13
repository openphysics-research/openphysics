import { configStore, extensionManifests, recorded, resetVscodeMock, responses, tabGroups } from "./vscodeMock";
import * as vscode from "vscode";
import { strict as assert } from "node:assert";
import { test } from "node:test";
import { openLiteraturePdf } from "../literaturePdfOpener";

const pdf = "/papers/a paper.pdf";
function viewer(pattern = "*.pdf", viewType = "example.pdf", priority = "default") {
  extensionManifests.push({ id: viewType, isActive: false, packageJSON: {
    contributes: { customEditors: [{ viewType, priority, selector: [{ filenamePattern: pattern }] }] },
  } });
}
function textTab() {
  return { input: new vscode.TabInputText(vscode.Uri.file(pdf)), isActive: true };
}

test("the default delegates all editor preferences to VS Code and does not activate or pick a provider", async () => {
  resetVscodeMock();
  viewer();
  viewer("*.{pdf,PDF}", "second.pdf");
  configStore.set("workbench", new Map([["editorAssociations", { "*.pdf": "second.pdf" }]]));
  const logs: string[] = [];
  await openLiteraturePdf(pdf, 9, (line) => logs.push(line));
  assert.equal(recorded.executeCommand.length, 1);
  const [command, uri, options] = recorded.executeCommand[0];
  assert.equal(command, "vscode.open");
  assert.equal((uri as vscode.Uri).fsPath, pdf, "no unsupported #page fragment");
  assert.deepEqual(options, { preview: false, viewColumn: vscode.ViewColumn.Beside });
  assert.deepEqual(recorded.configUpdates, [], "VS Code owns editor associations");
  assert.deepEqual(recorded.openExternal, []);
  assert.ok(logs.some((line) => line.includes("page 9") && line.includes("no supported")));
});

test("system preference bypasses installed internal viewers and is read again for each open", async () => {
  resetVscodeMock();
  viewer();
  configStore.set("openphysics.literature", new Map([["pdfViewer", "system"]]));
  await openLiteraturePdf(pdf);
  assert.deepEqual(recorded.executeCommand, []);
  assert.deepEqual(recorded.openExternal, [pdf]);
  configStore.get("openphysics.literature")!.set("pdfViewer", "vscode");
  await openLiteraturePdf(pdf);
  assert.equal(recorded.executeCommand[0][0], "vscode.open");
});

test("missing PDF support goes to the system, including when only a generic hex editor is installed", async () => {
  for (const pattern of [undefined, "*", "**/*", "*.png", "/other/*.pdf"]) {
    resetVscodeMock();
    if (pattern) viewer(pattern);
    await openLiteraturePdf(pdf);
    assert.deepEqual(recorded.openExternal, [pdf]);
    assert.deepEqual(recorded.executeCommand, []);
  }
});

test("PDF-specific selectors accept braces, absolute paths and uppercase extensions", async () => {
  for (const pattern of ["*.{pdf,xps}", "**/*.PDF", "/papers/*.pdf"]) {
    resetVscodeMock();
    viewer(pattern);
    await openLiteraturePdf(pdf);
    assert.equal(recorded.executeCommand[0][0], "vscode.open");
    assert.deepEqual(recorded.openExternal, []);
  }
});

test("an already-open PDF reuses its group", async () => {
  resetVscodeMock();
  viewer();
  tabGroups.all = [{ viewColumn: 3, tabs: [{ input: new vscode.TabInputCustom(vscode.Uri.file(pdf), "example.pdf") }] }];
  await openLiteraturePdf(pdf);
  assert.equal((recorded.executeCommand[0][2] as vscode.TextDocumentShowOptions).viewColumn, 3);
});

test("an internal opening exception falls back to the ordinary system viewer", async () => {
  resetVscodeMock();
  viewer();
  responses.executeCommand.push(new Error("provider unavailable"));
  const logs: string[] = [];
  await openLiteraturePdf(pdf, undefined, (line) => logs.push(line));
  assert.deepEqual(recorded.openExternal, [pdf]);
  assert.ok(logs.some((line) => line.includes("provider unavailable")));
});

test("a text tab in another group cannot trigger a picker on the opened PDF viewer", async () => {
  resetVscodeMock();
  viewer();
  const old = textTab();
  tabGroups.all = [{ viewColumn: 1, tabs: [old] }];
  responses.executeCommand.push(() => {
    tabGroups.all = [
      { viewColumn: 1, tabs: [old], isActive: false },
      { viewColumn: 2, tabs: [{ input: new vscode.TabInputCustom(vscode.Uri.file(pdf), "example.pdf"), isActive: true }], isActive: true },
    ];
  });
  await openLiteraturePdf(pdf);
  assert.equal(recorded.executeCommand.length, 1);
  assert.deepEqual(recorded.openExternal, []);
});

test("option-only viewers use VS Code's own picker and cancellation never opens another application", async () => {
  resetVscodeMock();
  viewer("*.pdf", "example.pdf", "option");
  const tab = textTab();
  responses.executeCommand.push(() => { tabGroups.all = [{ tabs: [tab], viewColumn: 2 }]; });
  await openLiteraturePdf(pdf);
  assert.deepEqual(recorded.executeCommand.map((args) => args[0]), ["vscode.open", "workbench.action.reopenWithEditor"]);
  assert.deepEqual(recorded.openExternal, []);
  assert.deepEqual(recorded.closedTabs, [[tab]], "only the new binary-text tab is cleaned up");
});

test("picking an internal PDF editor keeps the PDF there without changing OpenPhysics preferences", async () => {
  resetVscodeMock();
  viewer("*.pdf", "example.pdf", "option");
  const tab = textTab();
  responses.executeCommand.push(
    () => { tabGroups.all = [{ tabs: [tab], viewColumn: 2 }]; },
    () => { tabGroups.all = [{ tabs: [{ input: new vscode.TabInputCustom(vscode.Uri.file(pdf), "example.pdf"), isActive: true }], viewColumn: 2 }]; },
  );
  await openLiteraturePdf(pdf);
  assert.deepEqual(recorded.openExternal, []);
  assert.deepEqual(recorded.configUpdates, []);
  assert.deepEqual(recorded.closedTabs, []);
});

test("a supported system viewer receives the mapped page; an unsupported one opens the plain file", async () => {
  for (const supported of [true, false]) {
    resetVscodeMock();
    const calls: unknown[] = [];
    await openLiteraturePdf(pdf, 7, undefined, async (...args) => { calls.push(args); return supported; });
    assert.deepEqual(calls, [[pdf, 7]]);
    assert.deepEqual(recorded.openExternal, supported ? [] : [pdf]);
  }
});

test("absent or invalid page locations never invoke a page-specific adapter", async () => {
  for (const page of [undefined, 0, -1, NaN, 1.5, Infinity]) {
    resetVscodeMock();
    await openLiteraturePdf(pdf, page, undefined, async () => { throw new Error("must not be called"); });
    assert.deepEqual(recorded.openExternal, [pdf]);
  }
});

test("system opening failures propagate to the panel's visible error handling", async () => {
  resetVscodeMock();
  responses.openExternal.push(false);
  await assert.rejects(openLiteraturePdf(pdf), /No system application/);
  responses.openExternal.push(new Error("launcher failed"));
  await assert.rejects(openLiteraturePdf(pdf), /launcher failed/);
});
