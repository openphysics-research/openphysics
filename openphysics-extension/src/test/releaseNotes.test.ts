// Importing the vscode double first installs the `require("vscode")` hook before
// releaseNotes (which imports vscode) loads below.
import { resetVscodeMock, recorded, vscodeMock } from "./vscodeMock";
import {
  RELEASE_NOTES_SEEN_KEY,
  markReleaseNotesSeen,
  onReleaseNotesSeen,
  releaseNotesButtonLabel,
  releaseNotesPath,
  seenReleaseVersion,
  shippedReleaseVersion,
  showReleaseNotes,
  unseenReleaseNotesVersion,
} from "../releaseNotes";
import { makeContext, tmpDir } from "./backendFixture";

import { strict as assert } from "node:assert";
import { test } from "node:test";
import * as fs from "node:fs";
import * as path from "node:path";
import type * as vscode from "vscode";

const { Production, Development } = vscodeMock.ExtensionMode;

/** An extension root nested one level under a tree, so the development host's
 *  "one level up" lands on a directory this test owns. */
function nestedRoot(): { tree: string; root: string } {
  const tree = tmpDir();
  const root = path.join(tree, "ext");
  fs.mkdirSync(root);
  return { tree, root };
}

function contextAt(root: string, extensionMode: number): vscode.ExtensionContext {
  return { ...makeContext(root), extensionMode } as unknown as vscode.ExtensionContext;
}

test("a packaged host reads the copy staged for it at the extension root, then the Marketplace's, and nothing else", () => {
  const { tree, root } = nestedRoot();
  fs.writeFileSync(path.join(tree, "CHANGELOG.md"), "# tree copy\n");
  fs.writeFileSync(path.join(tree, "RELEASE-NOTES.md"), "# tree copy\n");
  assert.equal(releaseNotesPath(contextAt(root, Production)), undefined, "the tree's file is not the packaged copy");
  // vsce packages CHANGELOG.md as changelog.md, its relative links rewritten
  // to the hosted repository.
  fs.writeFileSync(path.join(root, "changelog.md"), "# the Marketplace's copy\n");
  assert.equal(releaseNotesPath(contextAt(root, Production)), path.join(root, "changelog.md"));
  // The build stages RELEASE-NOTES.md with the links as written: the copy to open.
  fs.writeFileSync(path.join(root, "RELEASE-NOTES.md"), "# the extension's copy\n");
  assert.equal(releaseNotesPath(contextAt(root, Production)), path.join(root, "RELEASE-NOTES.md"));
});

test("a development host prefers the source tree's file and falls back to a build's copy", () => {
  const { tree, root } = nestedRoot();
  assert.equal(releaseNotesPath(contextAt(root, Development)), undefined);
  fs.writeFileSync(path.join(root, "CHANGELOG.md"), "# packaged copy\n");
  assert.equal(releaseNotesPath(contextAt(root, Development)), path.join(root, "CHANGELOG.md"));
  fs.writeFileSync(path.join(tree, "CHANGELOG.md"), "# tree copy\n");
  assert.equal(
    releaseNotesPath(contextAt(root, Development)),
    path.join(root, "..", "CHANGELOG.md"),
    "a copy left by an earlier build never shadows the live file"
  );
});

test("marking a version as read records it once and notifies; a repeat or no version is silent", async () => {
  const context = makeContext(tmpDir());
  let notified = 0;
  onReleaseNotesSeen(() => { notified += 1; });

  await markReleaseNotesSeen(context, undefined);
  assert.equal(seenReleaseVersion(context), undefined);
  assert.equal(notified, 0);

  await markReleaseNotesSeen(context, "9.9.10");
  assert.equal(context.globalState.get(RELEASE_NOTES_SEEN_KEY), "9.9.10");
  assert.equal(notified, 1);

  await markReleaseNotesSeen(context, "9.9.10");
  assert.equal(notified, 1, "recording the version already recorded is not a change");
});

test("the unread version is the healthy installed one until it is recorded", async () => {
  const context = makeContext(tmpDir());
  const healthy = { status: "healthy", installedVersion: "9.9.10", bundledVersion: "9.9.10" };
  assert.equal(unseenReleaseNotesVersion(context, healthy), "9.9.10");
  await markReleaseNotesSeen(context, "9.9.10");
  assert.equal(unseenReleaseNotesVersion(context, healthy), undefined);
});

test("showReleaseNotes opens the shipped file in the markdown preview and records the shipped version", async () => {
  resetVscodeMock();
  const { root } = nestedRoot();
  const file = path.join(root, "RELEASE-NOTES.md");
  fs.writeFileSync(file, "# notes\n");
  fs.writeFileSync(path.join(root, "changelog.md"), "# the Marketplace's copy\n");
  const context = contextAt(root, Production);

  // Read while the upgrade is still pending: the notes lead with the bundled
  // version, so that is what is recorded — the upgrade then raises no nudge.
  await showReleaseNotes(context, { status: "update", installedVersion: "9.9.8", bundledVersion: "9.9.10" });

  assert.equal(recorded.executeCommand.length, 1);
  assert.equal(recorded.executeCommand[0][0], "markdown.showPreview");
  assert.equal((recorded.executeCommand[0][1] as { fsPath: string }).fsPath, file);
  assert.equal(seenReleaseVersion(context), "9.9.10");
});

test("showReleaseNotes on a build without the file says so and records nothing", async () => {
  resetVscodeMock();
  const { root } = nestedRoot();
  const context = contextAt(root, Production);

  await showReleaseNotes(context, { status: "healthy", installedVersion: "9.9.10", bundledVersion: "9.9.10" });

  assert.deepEqual(recorded.executeCommand, []);
  assert.match(String(recorded.showInformationMessage[0]?.[0]), /no release notes/);
  assert.equal(seenReleaseVersion(context), undefined);
});

test("the shipped version is the bundled one, and the installed one when nothing is bundled", () => {
  assert.equal(shippedReleaseVersion({ status: "update", installedVersion: "1", bundledVersion: "2" }), "2");
  assert.equal(shippedReleaseVersion({ status: "healthy", installedVersion: "1" }), "1");
  assert.equal(shippedReleaseVersion(undefined), undefined);
});

test("the footer label names the unread version, and is plain otherwise", () => {
  assert.equal(releaseNotesButtonLabel("9.9.10"), "What's new in 9.9.10");
  assert.equal(releaseNotesButtonLabel(undefined), "Release notes");
});
