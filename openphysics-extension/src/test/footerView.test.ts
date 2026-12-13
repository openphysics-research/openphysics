// Importing the vscode double first installs the `require("vscode")` hook before
// footerView / backendSetup (which import vscode) load below.
import { resetVscodeMock, recorded, configStore, makeWebviewPanel } from "./vscodeMock";
import {
  OpenPhysicsFooterViewProvider,
  footerClientScript,
  renderFooterHtml,
} from "../footerView";
import { refreshBackendState } from "../backendSetup";
import { RELEASE_NOTES_COMMAND } from "../releaseNotes";
import { makeContext, tmpDir, writeBundledPayload, writeInstalledBackend } from "./backendFixture";

import { strict as assert } from "node:assert";
import { test } from "node:test";
import { JSDOM } from "jsdom";
import type * as vscode from "vscode";

const VERSIONS = { extensionVersion: "1.2.3", backendVersion: "9.9.10", releaseNotesLabel: "Release notes" };

/** Parse the rendered footer, then run its client script against that document —
 *  the inline `<script>` stays inert under `outside-only`, so the markup and the
 *  runtime are exercised as a pair. */
function mount(versions = VERSIONS) {
  const dom = new JSDOM(renderFooterHtml(versions, "TESTNONCE"), { runScripts: "outside-only" });
  const posts: any[] = [];
  (dom.window as any).acquireVsCodeApi = () => ({ postMessage: (m: unknown) => posts.push(m) });
  dom.window.eval(footerClientScript());
  return { dom, posts };
}

/** A resolved provider over the webview double (it carries the surface a
 *  WebviewView resolve touches: webview, onDidDispose, and inbound messages). */
function resolveProvider(extensionVersion = "1.2.3") {
  const provider = new OpenPhysicsFooterViewProvider(extensionVersion);
  const view = makeWebviewPanel();
  provider.resolveWebviewView(view as unknown as vscode.WebviewView);
  return { provider, view };
}

test("footer html carries both version lines, escaped", () => {
  const html = renderFooterHtml(
    { ...VERSIONS, backendVersion: '9.9.10"><img src=x onerror=alert(1)>' },
    "TESTNONCE"
  );
  assert.ok(html.includes('id="extension-version">1.2.3<'), "the extension version renders");
  assert.ok(
    html.includes("9.9.10&quot;&gt;&lt;img src=x onerror=alert(1)&gt;"),
    "the backend version is escaped"
  );
  assert.ok(!html.includes("<img"), "no markup survives from a version string");
});

test("footer html pins script-src to the nonce and uses no inline handlers", () => {
  const html = renderFooterHtml(VERSIONS, "TESTNONCE");
  assert.ok(
    html.includes(
      `content="default-src 'none'; script-src 'nonce-TESTNONCE'; style-src 'unsafe-inline';"`
    ),
    "the CSP is the panel CSP"
  );
  assert.ok(html.includes('<script nonce="TESTNONCE">'), "the script carries the nonce");
  assert.ok(!/\son[a-z]+\s*=/i.test(html), "no inline event handler attributes");
});

test("a versions message swaps both lines as text, never as markup", () => {
  const { dom } = mount();
  dom.window.dispatchEvent(
    new dom.window.MessageEvent("message", {
      data: { type: "versions", extensionVersion: "2.0.0", backendVersion: "<b>9.9.11</b>" },
    })
  );
  const doc = dom.window.document;
  assert.equal(doc.getElementById("extension-version")!.textContent, "2.0.0");
  assert.equal(doc.getElementById("backend-version")!.textContent, "<b>9.9.11</b>");
  assert.equal(doc.getElementById("backend-version")!.innerHTML, "&lt;b&gt;9.9.11&lt;/b&gt;");
});

test("the release-notes button posts its message, and its label reaches the document as text", () => {
  const { dom, posts } = mount({ ...VERSIONS, releaseNotesLabel: "What's new in <9.9.10>" });
  // spread: posted objects come from the jsdom realm (foreign prototype)
  assert.deepEqual({ ...posts[0] }, { type: "ready" });
  const button = dom.window.document.getElementById("release-notes") as HTMLButtonElement;
  assert.equal(button.textContent, "What's new in <9.9.10>");
  button.click();
  assert.deepEqual({ ...posts[1] }, { type: "releaseNotes" });
});

test("a versions message swaps the release-notes label as text, never as markup", () => {
  const { dom } = mount();
  dom.window.dispatchEvent(
    new dom.window.MessageEvent("message", {
      data: { ...VERSIONS, type: "versions", releaseNotesLabel: "<b>What's new</b>" },
    })
  );
  const button = dom.window.document.getElementById("release-notes")!;
  assert.equal(button.textContent, "<b>What's new</b>");
  assert.equal(button.innerHTML, "&lt;b&gt;What's new&lt;/b&gt;");
});

test("the provider runs the release-notes command for the button's message", () => {
  resetVscodeMock();
  const { view } = resolveProvider();
  view.__receive({ type: "releaseNotes" });
  assert.deepEqual(
    recorded.executeCommand.filter((call) => call[0] === RELEASE_NOTES_COMMAND),
    [[RELEASE_NOTES_COMMAND]]
  );
});

test("the label names the unread version the provider is told about, in the html and on refresh", () => {
  resetVscodeMock();
  let unseen: string | undefined = "9.9.10";
  const provider = new OpenPhysicsFooterViewProvider("1.2.3", () => unseen);
  const view = makeWebviewPanel();
  provider.resolveWebviewView(view as unknown as vscode.WebviewView);
  assert.ok(String(view.webview.html).includes("What&#39;s new in 9.9.10"), "the initial html names the version, escaped");

  unseen = undefined; // the notes were read
  recorded.posted.length = 0;
  provider.refresh();
  assert.equal((recorded.posted.at(-1) as { releaseNotesLabel: string }).releaseNotesLabel, "Release notes");
});

test("the provider is not a general command pipe", () => {
  resetVscodeMock();
  const { view } = resolveProvider();
  view.__receive({ type: "workbench.action.reloadWindow" });
  view.__receive({ type: "command", command: "workbench.action.reloadWindow" });
  assert.deepEqual(recorded.executeCommand, []);
});

test("the view renders 'not installed' until a backend install is detected", () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  configStore.set("openphysics.backend", new Map([["home", tmpDir()]])); // empty home → fresh
  refreshBackendState(makeContext(root));

  const { view } = resolveProvider("1.2.3");
  const html = String(view.webview.html);
  assert.ok(html.includes('id="backend-version">not installed<'), "backend line falls back");
  assert.ok(html.includes('id="extension-version">1.2.3<'), "extension line is the passed version");
});

test("refresh republishes the installed backend version to the view", () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  refreshBackendState(makeContext(root));

  const { provider } = resolveProvider("1.2.3");
  recorded.posted.length = 0;
  provider.refresh();
  assert.deepEqual(recorded.posted.at(-1), {
    type: "versions",
    extensionVersion: "1.2.3",
    backendVersion: "9.9.10",
    releaseNotesLabel: "Release notes",
  });
});

test("the client's ready handshake pulls the current versions", () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  refreshBackendState(makeContext(root));

  const { view } = resolveProvider("1.2.3");
  recorded.posted.length = 0;
  view.__receive({ type: "ready" });
  assert.deepEqual(recorded.posted.at(-1), {
    type: "versions",
    extensionVersion: "1.2.3",
    backendVersion: "9.9.10",
    releaseNotesLabel: "Release notes",
  });
});

test("the footer labels its rows Extension-then-Backend, values beside their labels", () => {
  const html = renderFooterHtml(
    { ...VERSIONS, backendVersion: "4.5.6" },
    "n0nce"
  );
  const rows = [...html.matchAll(/<span class="label">([^<]+)<\/span><span class="value" id="([^"]+)">([^<]*)</g)]
    .map((m) => [m[1], m[2], m[3]]);
  assert.deepEqual(rows, [
    ["Extension", "extension-version", "1.2.3"],
    ["Backend", "backend-version", "4.5.6"],
  ]);
});
