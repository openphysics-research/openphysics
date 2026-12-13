import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";
import { unseenReleaseVersion, type BackendVersionState } from "./dashboardModel";

/**
 * The shipped release notes, and which version of them this user has read.
 *
 * The build copies `CHANGELOG.md` — user-facing copy, one entry per release,
 * newest first — into the extension root, so the packaged file leads with the
 * entry for this extension's own version. Three affordances open it: the
 * "What's new" button on the post-update ready toast, the side-panel footer
 * button, and the dashboard inbox row that stands until the notes are read or
 * dismissed. The version read is recorded per user (`globalState`), so one
 * read covers every workspace; a fresh install records its own version, so a
 * first-run user gets the walkthrough rather than the notes.
 */

export const RELEASE_NOTES_COMMAND = "openphysics.showReleaseNotes";
export const RELEASE_NOTES_SEEN_KEY = "openphysics.releaseNotesSeenVersion";
/** The source tree's name, and the two names the notes are packaged under.
 *  The build stages the first as a copy for the extension to open. vsce
 *  packages `CHANGELOG.md` as the second: it lowercases the name on the way
 *  in, as it does the README's, and rewrites the file's relative links to the
 *  hosted repository for the Marketplace's changelog tab. The staged copy
 *  keeps its links, so one opens the shipped guide. */
const SOURCE_RELEASE_NOTES_FILE = "CHANGELOG.md";
const PACKAGED_RELEASE_NOTES_FILE = "RELEASE-NOTES.md";
const MARKETPLACE_RELEASE_NOTES_FILE = "changelog.md";

type SeenContext = Pick<vscode.ExtensionContext, "globalState">;
type PathContext = Pick<vscode.ExtensionContext, "extensionUri" | "extensionMode">;

const seenListeners: Array<() => void> = [];

/** Subscribe to the recorded version changing (the footer and the dashboard
 *  inbox both render from it). */
export function onReleaseNotesSeen(listener: () => void): void {
  seenListeners.push(listener);
}

/** The release-notes file to open. An installed extension holds the packaged
 *  copies at its root: the one staged for it, and after it the Marketplace's.
 *  A development host running from the source tree reads the public tree's
 *  file one level up first, so the copy a build stages at the extension root
 *  never shadows the live one. Undefined when none exists. */
export function releaseNotesPath(context: PathContext): string | undefined {
  const root = context.extensionUri.fsPath;
  const candidates =
    context.extensionMode === vscode.ExtensionMode.Development
      ? [path.join(root, "..", SOURCE_RELEASE_NOTES_FILE), path.join(root, SOURCE_RELEASE_NOTES_FILE)]
      : [path.join(root, PACKAGED_RELEASE_NOTES_FILE), path.join(root, MARKETPLACE_RELEASE_NOTES_FILE)];
  return candidates.find((candidate) => fs.existsSync(candidate));
}

export function seenReleaseVersion(context: SeenContext): string | undefined {
  return context.globalState.get<string>(RELEASE_NOTES_SEEN_KEY);
}

/** The installed version whose notes this user has not read, if any. */
export function unseenReleaseNotesVersion(
  context: SeenContext,
  state: BackendVersionState | undefined
): string | undefined {
  return unseenReleaseVersion(state, seenReleaseVersion(context));
}

/** Record `version` as read. No version (no backend state to name one)
 *  records nothing. */
export async function markReleaseNotesSeen(
  context: SeenContext,
  version: string | undefined
): Promise<void> {
  if (!version || seenReleaseVersion(context) === version) {
    return;
  }
  await context.globalState.update(RELEASE_NOTES_SEEN_KEY, version);
  for (const listener of seenListeners) {
    listener();
  }
}

/** The version the shipped notes lead with: the bundled one, which the
 *  installed one equals once an upgrade has landed. Reading the notes while a
 *  mismatch is outstanding therefore reads the incoming version's entry, and
 *  the upgrade that follows raises no further nudge. */
export function shippedReleaseVersion(state: BackendVersionState | undefined): string | undefined {
  return state?.bundledVersion ?? state?.installedVersion;
}

/** The footer button's label: names the unread version, or is plain. */
export function releaseNotesButtonLabel(unseenVersion: string | undefined): string {
  return unseenVersion ? `What's new in ${unseenVersion}` : "Release notes";
}

/** Open the shipped notes in the markdown preview and record them as read.
 *  A build without the file (a source tree that has not been built) says so
 *  instead of opening nothing. */
export async function showReleaseNotes(
  context: SeenContext & PathContext,
  state: BackendVersionState | undefined
): Promise<void> {
  const file = releaseNotesPath(context);
  if (!file) {
    void vscode.window.showInformationMessage("This OpenPhysics build carries no release notes.");
    return;
  }
  await vscode.commands.executeCommand("markdown.showPreview", vscode.Uri.file(file));
  await markReleaseNotesSeen(context, shippedReleaseVersion(state));
}
