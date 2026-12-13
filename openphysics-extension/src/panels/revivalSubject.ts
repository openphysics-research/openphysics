import * as vscode from "vscode";

/**
 * What a revived panel reopens on.
 *
 * A panel that is *about* something — the node an inspector inspects, the
 * filter a browser is showing, the row a settings page was sent to — holds that
 * subject in the instance, and the instance does not survive an extension-host
 * restart even though its editor does. VS Code hands a serializer the webview's
 * own `state`, but only what the webview itself wrote; the subject is host-side
 * knowledge, so it lives here, keyed by view type in workspace state.
 */
const KEY_PREFIX = "openphysics.revivalSubject.";

let memento: vscode.Memento | undefined;

/** Bind the store to the extension's workspace state. */
export function initRevivalSubjects(state: vscode.Memento): void {
  memento = state;
}

/** Record what a panel is currently about. `undefined` clears the record, so a
 *  panel reopened with no subject revives with none. */
export function rememberRevivalSubject(viewType: string, subject: unknown): void {
  void memento?.update(KEY_PREFIX + viewType, subject);
}

/** What the panel was last about, if anything. */
export function revivalSubject<T>(viewType: string): T | undefined {
  return memento?.get<T>(KEY_PREFIX + viewType);
}
