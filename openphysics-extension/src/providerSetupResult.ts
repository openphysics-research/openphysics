import * as vscode from "vscode";
import type { SetupAction } from "./types";

/**
 * The question asked before a provider setup action runs, and what the action
 * answered, shown to the person who ran it: the
 * result's own message as the notification, and the lists it carries — the
 * files it wrote or removed, and what its retire pass took, could not remove,
 * could not examine and left in place as the user's — in the output channel,
 * behind "Open details". A provider switch carries its setup's results back,
 * and they are shown the same way.
 */

// A setup action's notification where its result carries no message of its own
export const SETUP_ACTION_COMPLETED_MESSAGE = "OpenPhysics provider setup action completed.";
// The notification's one action, which shows the output channel
export const OPEN_DETAILS_ACTION = "Open details";

/** Each list a result can carry, in the order the channel prints them: the
 *  first on the result itself, the four after it under its `metadata`. */
const RESULT_LISTS: ReadonlyArray<{ key: string; inMetadata: boolean; heading: string }> = [
  // The channel's heading over the files a setup action wrote or removed
  { key: "changed_files", inMetadata: false, heading: "Files written or removed:" },
  // The channel's heading over what the retire pass took
  { key: "retired", inMetadata: true, heading: "Retired:" },
  // The channel's heading over what the retire pass could not remove
  { key: "retire_failed", inMetadata: true, heading: "Could not be removed:" },
  // The channel's heading over what the retire pass could not examine
  { key: "unexamined", inMetadata: true, heading: "Could not be examined:" },
  // The channel's heading over the entries the retire pass left as the user's
  { key: "retire_user_entries", inMetadata: true, heading: "Left in place as yours:" },
];

/** The modal question's one button. */
// The confirmation of a setup action's one button
export const RUN_SETUP_ACTION = "Run";

/**
 * Ask whether to run `action`, where it does not say it needs no
 * confirmation: a modal question naming it, with the description the engine
 * serves as the dialog's detail. Answers whether the action may run.
 */
export async function confirmSetupAction(
  action: Pick<SetupAction, "label" | "requires_confirmation" | "description">,
): Promise<boolean> {
  if (action.requires_confirmation === false) {
    return true;
  }
  const detail = typeof action.description === "string" && action.description.trim()
    ? action.description.trim()
    : undefined;
  const choice = await vscode.window.showWarningMessage(
    // The confirmation of a setup action, its question
    `Run “${action.label}”?`,
    detail === undefined ? { modal: true } : { modal: true, detail },
    RUN_SETUP_ACTION,
  );
  return choice === RUN_SETUP_ACTION;
}

export interface SetupResultReport {
  /** The notification's text. */
  message: string;
  /** What goes to the output channel: a head, then each list that holds anything. */
  lines: string[];
  /** Whether the result says its own work was left undone. */
  failed: boolean;
}

/**
 * A text made safe to hand a notification. VS Code reads a notification's text
 * for Markdown links, `command:` links among them, and engine text names files
 * of the project, so a zero-width space is put between every `]` and a `(` that
 * follows it. The output channel's lines are written as they are.
 */
export function notificationText(text: string): string {
  return text.replace(/\](?=\()/g, "]\u200b");
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A value the channel prints as it is where it is a string, as JSON otherwise. */
function asText(value: unknown): string {
  if (typeof value === "string") {
    return value;
  }
  return value === undefined ? "null" : String(JSON.stringify(value));
}

/** The report of one setup action's result. Pure. */
export function setupResultReport(result: unknown): SetupResultReport {
  if (!isRecord(result)) {
    return { message: SETUP_ACTION_COMPLETED_MESSAGE, lines: [], failed: false };
  }
  const message = typeof result.message === "string" && result.message.trim()
    ? result.message.trim()
    : SETUP_ACTION_COMPLETED_MESSAGE;
  const metadata = isRecord(result.metadata) ? result.metadata : {};
  // The head of a setup action's result in the output channel
  const lines = [`OpenPhysics provider setup action ${asText(result.action_id)}: ${message}`];
  for (const list of RESULT_LISTS) {
    const items = list.inMetadata ? metadata[list.key] : result[list.key];
    if (!Array.isArray(items) || items.length === 0) {
      continue;
    }
    lines.push(list.heading);
    for (const item of items) {
      lines.push(`  ${asText(item)}`);
    }
  }
  const retireFailed = metadata.retire_failed;
  const failed = (Array.isArray(retireFailed) && retireFailed.length > 0)
    || typeof metadata.event === "string";
  return { message, lines, failed };
}

/** The result a manual run shows: the retry's answer where there is one. */
export function setupResultToShow(first: unknown, retry: unknown): unknown {
  return retry !== undefined ? retry : first;
}

/** Take a notification's answer when it comes, without the caller waiting on
 *  it, and run "Open details" where it was chosen. */
function offerDetails(shown: Thenable<string | undefined>): void {
  void Promise.resolve(shown)
    .then((choice) =>
      choice === OPEN_DETAILS_ACTION
        ? vscode.commands.executeCommand("openphysics.showOutput")
        : undefined
    )
    .then(undefined, () => undefined);
}

/**
 * Append a result's lines to the output channel and show its message, with
 * "Open details" where the result put a list there. Answers nothing and awaits
 * nothing, so the command that asked settles when its own work has.
 */
export function showSetupResult(result: unknown, appendLine: (line: string) => void): void {
  const report = setupResultReport(result);
  for (const line of report.lines) {
    appendLine(line);
  }
  const actions = report.lines.length > 1 ? [OPEN_DETAILS_ACTION] : [];
  offerDetails(
    report.failed
      ? vscode.window.showWarningMessage(notificationText(report.message), ...actions)
      : vscode.window.showInformationMessage(notificationText(report.message), ...actions)
  );
}

/**
 * Show what a provider switch's setup answered: each result, in order, and
 * then, where an action raised, a warning naming the failure, with "Open
 * details" where a result of that switch put a list in the channel. An answer
 * of any other shape shows nothing.
 */
export function showProviderSwitchSetup(answer: unknown, appendLine: (line: string) => void): void {
  if (!isRecord(answer) || !isRecord(answer.provider_setup)) {
    return;
  }
  const { results, error } = answer.provider_setup;
  let listed = false;
  if (Array.isArray(results)) {
    for (const result of results) {
      if (!isRecord(result)) {
        continue;
      }
      listed = listed || setupResultReport(result).lines.length > 1;
      showSetupResult(result, appendLine);
    }
  }
  if (typeof error === "string" && error.trim()) {
    const failure = error.trim();
    // The output channel's line for a provider switch whose setup did not complete
    appendLine(`OpenPhysics provider switch: the setup did not complete: ${failure}`);
    offerDetails(
      vscode.window.showWarningMessage(
        // The warning after a provider switch whose setup did not complete
        notificationText(`The provider changed, but its setup did not complete: ${failure}`),
        ...(listed ? [OPEN_DETAILS_ACTION] : [])
      )
    );
  }
}
