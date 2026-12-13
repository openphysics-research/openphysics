// Install the vscode runtime double before loading the class under test.
import { makeWebviewPanel, recorded, resetVscodeMock } from "./vscodeMock";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "../panels/webviewPanelBase";

import { strict as assert } from "node:assert";
import { test } from "node:test";
import * as vscode from "vscode";

/**
 * The smallest panel that exercises the base class: it counts renders, records
 * what the webview sent it, and exposes `post` so a test can prove the pipe is
 * connected in the direction the panel writes as well.
 */
class ProbePanel extends OpenPhysicsWebviewPanel {
  renders = 0;
  received: unknown[] = [];

  protected readonly options: WebviewPanelOptions = {
    viewType: "probe",
    title: "Probe",
    viewColumn: vscode.ViewColumn.Active,
  };

  protected renderHtml(): string {
    this.renders += 1;
    return `<html>render ${this.renders}</html>`;
  }

  protected async handleMessage(message: any): Promise<void> {
    this.received.push(message);
  }

  async open(): Promise<void> {
    this.ensurePanel();
  }

  send(type: string): void {
    this.post(type);
  }
}

test("a revived editor becomes the panel's own, rendered and wired", async () => {
  resetVscodeMock();
  const panel = new ProbePanel();
  const revived = makeWebviewPanel();

  await panel.reviveWith(revived as any, () => panel.open());

  // Re-rendered onto the editor VS Code kept: the DOM that survived belongs to
  // an extension host that is gone.
  assert.equal(panel.renders, 1);
  assert.equal(revived.webview.html, "<html>render 1</html>");
  // Inbound: the button presses that went nowhere before now arrive.
  revived.__receive({ type: "ready" });
  revived.__receive({ type: "click" });
  assert.deepEqual(panel.received, [{ type: "click" }]);
  // Outbound: the ready handshake drained the queue onto this webview.
  panel.send("state");
  assert.deepEqual(recorded.posted.at(-1), { type: "state" });
});

test("revival does not steal focus, and the next open still reveals", async () => {
  resetVscodeMock();
  const panel = new ProbePanel();
  const revived = makeWebviewPanel();

  await panel.reviveWith(revived as any, () => panel.open());
  assert.equal(revived.__reveals, 0);

  // The suppression is one-shot: a command that opens the panel afterwards is
  // the user asking for it, and must bring it forward.
  await panel.open();
  assert.equal(revived.__reveals, 1);
});

test("adopting replaces a panel already open under the view type", async () => {
  resetVscodeMock();
  const panel = new ProbePanel();
  await panel.open();
  const stale = recorded.webviewPanels.at(-1);
  const revived = makeWebviewPanel();

  await panel.reviveWith(revived as any, () => panel.open());

  // The revived editor is the tab the user is looking at; the one this process
  // created for the same view type is the duplicate.
  assert.equal(stale.__disposed, true);
  assert.equal(revived.webview.html, "<html>render 2</html>");
  revived.__receive({ type: "ready" });
  panel.send("state");
  assert.deepEqual(recorded.posted.at(-1), { type: "state" });
});

test("a reopened panel is created where its orphan stood, without taking focus", async () => {
  resetVscodeMock();
  const panel = new ProbePanel();

  await panel.reopenAt(vscode.ViewColumn.Two, () => panel.open());

  const [, , showOptions] = recorded.webviewPanelArgs.at(-1)!;
  assert.deepEqual(showOptions, { viewColumn: vscode.ViewColumn.Two, preserveFocus: true });
  assert.equal(panel.renders, 1);
  // The placement is one-shot: it belongs to the reopen, not to the panel.
  await panel.open();
  assert.equal(recorded.webviewPanels.at(-1).__reveals, 1);
});

test("a placement is consumed even when the open path never creates a panel", async () => {
  resetVscodeMock();
  const panel = new ProbePanel();
  await panel.open();
  recorded.webviewPanelArgs.length = 0;

  // A panel already open under the view type is revealed, and the placement
  // does not linger to move a later open.
  await panel.reopenAt(vscode.ViewColumn.Two, () => panel.open());
  assert.equal(recorded.webviewPanelArgs.length, 0);

  recorded.webviewPanels.at(-1).dispose();
  await panel.open();
  const [, , showOptions] = recorded.webviewPanelArgs.at(-1)!;
  assert.equal(showOptions, vscode.ViewColumn.Active);
});
