import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";
import {
  backendInterpreter,
  detect,
  provision,
  recordInstalledArchitecture,
  removeBackend,
  rollback,
  type DetectResult,
  type DetectStatus,
  type BackendDeps,
} from "./bootstrap/backend";
import { hostFromProcess } from "./bootstrap/paths";
import { compareVersions, isCancellation, runCommand } from "./bootstrap/uvRunner";
import { isLockHeld } from "./bootstrap/lock";
import { type UpdateNotice } from "./bootstrap/manifest";
import { RELEASE_NOTES_COMMAND, markReleaseNotesSeen } from "./releaseNotes";

/**
 * UI wiring for the machine-level backend bootstrap: a read-only
 * check on every activation, consent-gated provisioning, explicit
 * update/rollback/repair/remove commands. Nothing runs silently.
 */

const STATE_CONTEXT_KEY = "openphysics.backendState";
const HEALTHY_CONTEXT_KEY = "openphysics.backendHealthy";
const ATTENTION_CONTEXT_KEY = "openphysics.backendAttention";
const ATTENTION_STATES = new Set(["fresh", "incomplete", "update", "downgrade"]);
const BACKEND_UPDATE_TOAST_VERSION_KEY = "openphysics.backendUpdateToastVersion";
const UPGRADE_BACKEND_ACTION = "Upgrade backend";
const WHATS_NEW_ACTION = "What's new";
/** What a press on a duplicated affordance is answered with while another
 *  backend gesture (setup, rollback, remove, install-location) still runs. */
const BACKEND_GESTURE_BUSY_MESSAGE = "An OpenPhysics backend action is already running.";

let lastDetect: DetectResult | undefined;
const backendStateListeners: Array<(state: DetectResult) => void> = [];
const backendProvisionedListeners: Array<(outcome: ProvisionOutcome) => void> = [];

let backendGestureInFlight = false;

/**
 * The backend commands are mutually exclusive within a window. A second gesture
 * while one is running is the user clicking twice — the panel row, the dashboard
 * button, and the walkthrough link all reach the same commands — not a request
 * to run twice. Suppressing it here, at the one point they funnel through, is
 * what keeps two invocations from racing the cross-process lock against each
 * other. Choosing the install location joins them because the destination is an
 * input to provisioning, not something to change while one is running.
 *
 * Silent by default: the first gesture's progress notification is already on
 * screen, so a "already running" message would itself be the popup noise this
 * guard exists to prevent. A caller whose affordance is duplicated on a surface
 * that does not carry that progress passes `whenBusy` to say so instead.
 */
async function oneBackendGestureAtATime(
  run: () => Promise<void>,
  whenBusy?: () => void
): Promise<void> {
  if (backendGestureInFlight) {
    whenBusy?.();
    return;
  }
  backendGestureInFlight = true;
  try {
    await run();
  } finally {
    backendGestureInFlight = false;
  }
}

/** What a completed backend installation or rollback changed. */
export interface ProvisionOutcome {
  /** The status detect() reported before this operation ran. */
  before: DetectStatus;
  /** The state detect() reports now. */
  after: DetectResult;
  /** Rollback replaces a running environment even when it started healthy. */
  operation?: "provision" | "rollback";
}

/** The most recent backend DetectResult (for the side panel / dashboard). */
export function getBackendState(): DetectResult | undefined {
  return lastDetect;
}

/** Subscribe to backend-state changes (published by refreshBackendState). */
export function onBackendStateChanged(listener: (state: DetectResult) => void): void {
  backendStateListeners.push(listener);
}

/** Subscribe to successful provisions and rollbacks (published by finishProvision). */
export function onBackendProvisioned(listener: (outcome: ProvisionOutcome) => void): void {
  backendProvisionedListeners.push(listener);
}

function homeOverrideSetting(): string | undefined {
  const value = vscode.workspace.getConfiguration("openphysics.backend").get<string>("home");
  return value && value.trim() ? value.trim() : undefined;
}

export function backendDeps(context: vscode.ExtensionContext, log?: (line: string) => void): BackendDeps {
  return {
    extensionRoot: context.extensionUri.fsPath,
    host: hostFromProcess(),
    homeOverride: homeOverrideSetting(),
    log,
  };
}

/** Read-only activation check; publishes the welcome-view context keys. */
export function refreshBackendState(context: vscode.ExtensionContext): DetectResult {
  const result = detect(backendDeps(context));
  lastDetect = result;
  void vscode.commands.executeCommand("setContext", STATE_CONTEXT_KEY, result.status);
  void vscode.commands.executeCommand("setContext", HEALTHY_CONTEXT_KEY, result.status === "healthy");
  void vscode.commands.executeCommand(
    "setContext",
    ATTENTION_CONTEXT_KEY,
    ATTENTION_STATES.has(result.status)
  );
  for (const listener of backendStateListeners) {
    listener(result);
  }
  return result;
}

/**
 * Record the installed interpreter's architecture, once per activation, for an
 * install provisioned before the bootstrap journalled it. It costs one
 * selfcheck subprocess, so it runs behind activation rather than inside the
 * read-only `detect`; the republished state is what puts the translated-build
 * warning on the panel.
 */
export async function refreshInstalledArchitecture(
  context: vscode.ExtensionContext
): Promise<void> {
  try {
    if (await recordInstalledArchitecture(backendDeps(context))) {
      refreshBackendState(context);
    }
  } catch {
    // A reading we could not take says nothing; the panel keeps what it has.
  }
}

/**
 * Surface the backend half of an extension update once per bundled version.
 * The side panel remains the durable update affordance; this notification is
 * the activation-time nudge for users who do not have that container open.
 */
export async function showBackendUpdateToast(
  context: vscode.ExtensionContext,
  detected: DetectResult
): Promise<void> {
  if (detected.status !== "update" || !detected.bundledVersion) {
    return;
  }
  if (context.globalState.get<string>(BACKEND_UPDATE_TOAST_VERSION_KEY) === detected.bundledVersion) {
    return;
  }

  // Record before opening the notification so simultaneous window activation
  // does not turn one frontend release into a recurring prompt.
  await context.globalState.update(
    BACKEND_UPDATE_TOAST_VERSION_KEY,
    detected.bundledVersion
  );
  const choice = await vscode.window.showInformationMessage(
    `The OpenPhysics extension was updated to ${detected.bundledVersion}, but the backend is still `
      + `${detected.installedVersion ?? "an older version"}. Upgrade the backend to keep them in sync.`,
    UPGRADE_BACKEND_ACTION
  );
  if (choice === UPGRADE_BACKEND_ACTION) {
    await vscode.commands.executeCommand("openphysics.setupBackend", {
      onlyIfOutdated: true,
    } satisfies SetupBackendOptions);
  }
}

/**
 * Where every provision attempt ends, success or failure: republish the backend
 * state (the panel, the welcome-view context keys, and the footer all read it,
 * so a stale one is what shows an install prompt over a finished install), and
 * on success announce the installed environment to the post-install wiring.
 * Rollback uses the same completion path after restoring the previous venv.
 */
export function finishProvision(
  context: vscode.ExtensionContext,
  before: DetectStatus,
  succeeded: boolean,
  operation: ProvisionOutcome["operation"] = "provision"
): DetectResult {
  const after = refreshBackendState(context);
  if (succeeded) {
    for (const listener of backendProvisionedListeners) {
      listener({ before, after, operation });
    }
  }
  return after;
}

// The line shown when the engine has been restarted after an install, an update, a reinstall, a repair or a rollback
export const ENGINE_RESTARTED_AFTER_INSTALL_MESSAGE = "OpenPhysics engine restarted on the installed version.";
// The line that ships for a restart: shown by Restart Engine, and after an install where a developer's own interpreter runs the engine
export const ENGINE_RESTARTED_MESSAGE = "OpenPhysics engine restarted.";

/**
 * Every completed install swaps the backend's directory contents under an
 * engine that is still running what was there before — an update, a
 * downgrade, a reinstall of the installed version, a resumed or repaired
 * installation, a fresh install over a home that was wiped or moved, and a
 * rollback alike — so a running engine is replaced, whatever the operation
 * began at. The restart is handed the line it shows: the installed version's
 * where the engine runs from the backend, the plain restart line where it
 * runs from a developer's own interpreter, which runs no installed version.
 */
export async function restartEngineAfterProvision(
  outcome: ProvisionOutcome,
  engineRunning: boolean,
  restartEngine: (message: string) => Promise<boolean>,
  developerInterpreter = false,
): Promise<boolean> {
  if (!engineRunning) {
    return false;
  }
  const message = developerInterpreter
    ? ENGINE_RESTARTED_MESSAGE
    : ENGINE_RESTARTED_AFTER_INSTALL_MESSAGE;
  try {
    return await restartEngine(message);
  } catch {
    // The restart path surfaces its own failure notification; a rejection
    // reaching the fire-and-forget caller would only be an unhandled one.
    return false;
  }
}

/** The interpreter for daemon spawning: explicit pythonPath override wins;
 *  otherwise the provisioned backend's venv interpreter when it exists. */
export function resolveDaemonPythonPath(context: vscode.ExtensionContext, explicit: string): string {
  if (explicit.trim()) {
    return explicit.trim();
  }
  const interpreter = backendInterpreter(backendDeps(context));
  return fs.existsSync(interpreter) ? interpreter : "";
}

// Confirmation copy for the update / downgrade paths. Fresh and incomplete
// installs skip the modal — the side panel already shows the size and location,
// so the "Finish installing" click is the consent.
function describe(detected: DetectResult): { title: string; body: string } {
  switch (detected.status) {
    case "update":
      return {
        title: "Update OpenPhysics?",
        body:
          `${detected.detail}. The update is staged and verified before it goes live; `
          + `your projects are untouched and the previous version is kept for one-step rollback.`
          + noticeSuffix(detected.updateNotice),
      };
    case "downgrade":
      return {
        title: "Reinstall OpenPhysics?",
        body: `${detected.detail}. Proceeding will DOWNGRADE OpenPhysics to match this extension.`,
      };
    default:
      return { title: "Reinstall OpenPhysics?", body: detected.detail };
  }
}

/** A release-authored update notice, appended to the update dialog when its
 *  severity warrants surfacing (important/critical). */
export function noticeSuffix(notice: UpdateNotice | undefined): string {
  if (!notice || (notice.severity !== "important" && notice.severity !== "critical")) {
    return "";
  }
  return `\n\n${notice.title}: ${notice.body}`;
}

interface AuthoringStatus {
  applicable: boolean;
  clean?: boolean;
  modified?: string[];
  added?: string[];
  removed?: string[];
  error?: string;
}

/** Ask the installed backend whether the user has edited its bundled
 *  skill-source/schemas (daemon `--authoring-check`). Fail-open: any error
 *  reports not-applicable, so a broken check never blocks an update. */
async function checkAuthoringEdits(deps: BackendDeps): Promise<AuthoringStatus> {
  const python = backendInterpreter(deps);
  try {
    const result = await runCommand(python, ["-P", "-m", "openphysics.daemon", "--authoring-check"], {
      timeoutMs: 30000,
    });
    const line = result.stdout.trim().split(/\r?\n/).pop() ?? "";
    return JSON.parse(line) as AuthoringStatus;
  } catch (error) {
    return { applicable: false, error: error instanceof Error ? error.message : String(error) };
  }
}

function authoringEditList(status: AuthoringStatus): string[] {
  return [...(status.modified ?? []), ...(status.added ?? []), ...(status.removed ?? [])];
}

/** The update-postponed warning shown when authoring edits are detected.
 *  Returns true only when the user explicitly chooses to upgrade anyway. */
export async function showAuthoringPostponeDialog(
  status: AuthoringStatus,
  notice: UpdateNotice | undefined,
  output: vscode.OutputChannel
): Promise<boolean> {
  const edits = authoringEditList(status);
  const preview =
    edits.slice(0, 6).join(", ") + (edits.length > 6 ? `, +${edits.length - 6} more` : "");
  const escalation =
    notice && notice.severity === "critical"
      ? `\n\nThis update is important — ${notice.title}: ${notice.body}`
      : "";
  const choice = await vscode.window.showWarningMessage(
    "OpenPhysics update postponed",
    {
      modal: true,
      detail:
        `An update is available, but you have edited ${edits.length} authoring `
        + `file(s) in the installed skill-source: ${preview}. Updating replaces the installed `
        + `files and would overwrite these edits. "Upgrade anyway" backs them up first; otherwise `
        + `the update stays available so you can back them up and update later.`
        + escalation,
    },
    "Upgrade anyway",
    "Show edits"
  );
  if (choice === "Show edits") {
    output.appendLine(`[authoring] ${edits.length} edited file(s) blocking the automatic update:`);
    for (const file of edits) {
      output.appendLine(`  ${file}`);
    }
    output.show();
    return false;
  }
  return choice === "Upgrade anyway";
}

interface AuthoringRestoreResult {
  restored?: string[];
  skipped?: { path: string; reason: string }[];
  package_root?: string;
  error?: string;
}

/** Copy a backup directory's authoring edits back into the installed package
 *  (daemon `--authoring-restore`, the reverse of `--authoring-backup`). */
export async function restoreAuthoringBackup(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel,
  backupDir: string
): Promise<void> {
  const python = backendInterpreter(backendDeps(context));
  try {
    const result = await runCommand(
      python,
      ["-P", "-m", "openphysics.daemon", "--authoring-restore", backupDir],
      { timeoutMs: 60000 }
    );
    output.appendLine(`[authoring] ${result.stdout.trim()}`);
    const line = result.stdout.trim().split(/\r?\n/).pop() ?? "";
    const payload = JSON.parse(line) as AuthoringRestoreResult;
    const restored = payload.restored ?? [];
    const skipped = payload.skipped ?? [];
    if (skipped.length > 0) {
      for (const entry of skipped) {
        output.appendLine(`[authoring] skipped ${entry.path}: ${entry.reason}`);
      }
    }
    void vscode.window.showInformationMessage(
      restored.length > 0
        ? `Restored ${restored.length} authoring file(s) from ${backupDir}.`
          + (skipped.length > 0 ? ` ${skipped.length} skipped — see the output channel.` : "")
        : `No authoring files were restored from ${backupDir}.`
    );
  } catch (error) {
    output.appendLine(
      `[authoring] restore failed: ${error instanceof Error ? error.message : String(error)}`
    );
    void vscode.window.showErrorMessage(
      `OpenPhysics could not restore your authoring edits from ${backupDir}. `
        + "The backup directory is unchanged; see the output channel for details."
    );
  }
}

/** Prompt for a backup directory, then restore it. The command entry point:
 *  the notification path passes the directory it just wrote instead. */
export async function restoreAuthoringBackupCommand(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel
): Promise<void> {
  const detected = refreshBackendState(context);
  const picked = await vscode.window.showOpenDialog({
    canSelectFiles: false,
    canSelectFolders: true,
    canSelectMany: false,
    defaultUri: vscode.Uri.file(path.join(detected.home, "authoring-backup")),
    openLabel: "Restore",
    title: "Select an authoring-backup directory to restore",
  });
  const dir = picked?.[0]?.fsPath;
  if (!dir) {
    return;
  }
  return oneBackendGestureAtATime(() => restoreAuthoringBackup(context, output, dir));
}

/** Back up the user's authoring edits, then update. The daemon stages the
 *  backup into `<home>/authoring-backup/<version>-<timestamp>/` before the venv
 *  swap; a failed backup asks the user before proceeding without one. */
async function upgradeWithAuthoringBackup(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel,
  detected: DetectResult
): Promise<void> {
  const stamp = new Date().toISOString().replace(/[:.]/g, "-");
  const backupDir = path.join(
    detected.home,
    "authoring-backup",
    `${detected.installedVersion ?? "backend"}-${stamp}`
  );
  const python = backendInterpreter(backendDeps(context));
  let backedUp = false;
  try {
    const result = await runCommand(
      python,
      ["-P", "-m", "openphysics.daemon", "--authoring-backup", backupDir],
      { timeoutMs: 60000 }
    );
    output.appendLine(`[authoring] ${result.stdout.trim()}`);
    backedUp = true;
  } catch (error) {
    output.appendLine(
      `[authoring] backup failed: ${error instanceof Error ? error.message : String(error)}`
    );
    const proceed = await vscode.window.showWarningMessage(
      "OpenPhysics could not back up your authoring edits. Update anyway (your edits will be "
        + "lost), or cancel and back them up yourself?",
      { modal: true },
      "Update without backup"
    );
    if (proceed !== "Update without backup") {
      return;
    }
  }
  await runProvision(context, output, detected);
  if (!backedUp) {
    return;
  }
  // Offered only after the update: the restore copies into the installed
  // package, so running it before the venv swap would write edits the swap
  // then discards.
  const choice = await vscode.window.showInformationMessage(
    `Your authoring edits were backed up to ${backupDir} before updating.`,
    "Restore Edits"
  );
  if (choice === "Restore Edits") {
    await restoreAuthoringBackup(context, output, backupDir);
  }
}

/** How a caller of `openphysics.setupBackend` wants an already-current backend
 *  handled — the argument the command reads off `executeCommand`. */
export interface SetupBackendOptions {
  /**
   * Carried by the two affordances that offer the same version mismatch: the
   * activation toast and the dashboard's standing mismatch row/button. Either
   * one landing resolves the mismatch for both, so a press on the other is a
   * duplicate rather than a repair request — it re-detects and stops when the
   * versions already agree, and says so when a gesture is still running.
   */
  onlyIfOutdated?: boolean;
}

export async function setupBackendCommand(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel,
  options: SetupBackendOptions = {}
): Promise<void> {
  return oneBackendGestureAtATime(
    () => runSetupBackend(context, output, options),
    options.onlyIfOutdated
      ? () => void vscode.window.showInformationMessage(BACKEND_GESTURE_BUSY_MESSAGE)
      : undefined
  );
}

async function runSetupBackend(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel,
  options: SetupBackendOptions
): Promise<void> {
  const detected = refreshBackendState(context);
  if (detected.status === "no-payload" || detected.status === "unsupported") {
    void vscode.window.showErrorMessage(`OpenPhysics: ${detected.detail}`);
    return;
  }
  // A mismatch press against versions that now agree — the other affordance's
  // upgrade landed first. Nothing is outstanding, so nothing is offered.
  if (options.onlyIfOutdated && detected.status !== "update" && detected.status !== "downgrade") {
    return;
  }
  if (detected.status === "healthy") {
    const rerun = await vscode.window.showInformationMessage(
      `OpenPhysics ${detected.installedVersion} is already installed at ${detected.home}.`,
      "Reinstall",
      "Close"
    );
    if (rerun !== "Reinstall") {
      return;
    }
  } else if (detected.status === "update") {
    const authoring = await checkAuthoringEdits(backendDeps(context));
    if (authoring.applicable && authoring.clean === false) {
      if (await showAuthoringPostponeDialog(authoring, detected.updateNotice, output)) {
        await upgradeWithAuthoringBackup(context, output, detected);
      }
      return; // upgraded with backup, or postponed (update stays offered)
    }
    const prompt = describe(detected);
    if ((await vscode.window.showInformationMessage(prompt.title, { modal: true, detail: prompt.body }, "Update")) !== "Update") {
      return;
    }
  } else if (detected.status === "downgrade") {
    const prompt = describe(detected);
    if ((await vscode.window.showInformationMessage(prompt.title, { modal: true, detail: prompt.body }, "Reinstall")) !== "Reinstall") {
      return;
    }
  }
  // Fresh / incomplete reach here directly: the side panel already showed the
  // download size and install location, so the click is the consent — no modal.
  //
  // "Reinstall" (healthy or downgrade) is a deliberate repair request: the user
  // is telling us the install is wrong despite what detect() reports, so the
  // rebuild must happen even when the version already matches.
  const userRequestedRebuild =
    detected.status === "healthy" || detected.status === "downgrade";
  await runProvision(context, output, detected, userRequestedRebuild);
}

/**
 * Where a successful provision ends: the ready toast, plus the release-notes
 * bookkeeping the outcome implies. `detected` is what detect() reported
 * before the provision ran; `after` is what it reports now.
 *
 * An upgrade — the installed version went up — puts the way to the notes on
 * the toast, since that is what the user is looking at. The versions are
 * compared, not the detect status: an interrupted provision resumes as
 * `incomplete` whichever direction it was going, still naming the version
 * being replaced, so a resumed update counts, and a resumed downgrade or a
 * resumed reinstall of the same version does not. A first install (no
 * version was installed before) records the version just installed as read:
 * a first-run user gets the walkthrough, not the notes. The toast is not
 * awaited — the gesture guard would otherwise hold every other backend
 * command until it is dismissed.
 */
export async function announceProvisioned(
  context: vscode.ExtensionContext,
  detected: DetectResult,
  after: DetectResult
): Promise<void> {
  const firstInstall = detected.installedVersion === undefined;
  const upgraded =
    !firstInstall
    && after.installedVersion !== undefined
    && compareVersions(detected.installedVersion as string, after.installedVersion) < 0;
  if (firstInstall) {
    await markReleaseNotesSeen(context, after.installedVersion);
  }
  const ready = `OpenPhysics ${after.installedVersion} is ready.`;
  if (upgraded) {
    void vscode.window.showInformationMessage(ready, WHATS_NEW_ACTION).then((choice) => {
      if (choice === WHATS_NEW_ACTION) {
        void vscode.commands.executeCommand(RELEASE_NOTES_COMMAND);
      }
    });
  } else {
    void vscode.window.showInformationMessage(ready);
  }
}

/** The install-location "edit" affordance (side panel inline action, or the
 *  `Change Install Location` command). Stores `<picked>/openphysics` so the
 *  runtime lives in its own folder and never mingles with the user's files. */
export async function chooseInstallLocationCommand(context: vscode.ExtensionContext): Promise<void> {
  // The destination is an input to provisioning, so changing it while a
  // provision runs would leave the setting and the panel describing a location
  // the in-flight install is not writing to.
  return oneBackendGestureAtATime(() => runChooseInstallLocation(context));
}

async function runChooseInstallLocation(context: vscode.ExtensionContext): Promise<void> {
  const picked = await vscode.window.showOpenDialog({
    canSelectFiles: false,
    canSelectFolders: true,
    canSelectMany: false,
    openLabel: "Install OpenPhysics here",
  });
  if (!picked || picked.length === 0) {
    return;
  }
  await vscode.workspace
    .getConfiguration("openphysics.backend")
    .update("home", path.join(picked[0].fsPath, "openphysics"), vscode.ConfigurationTarget.Global);
  refreshBackendState(context); // reflect the new location in the panel now
}

/** Retry is worth offering — a network failure during the CPython or dependency
 *  install has no other recovery path, since only the uv version probe and the
 *  directory rename carry internal retries. It is bounded because an identical
 *  immediate retry helps only that transient case, and the offer stays on the
 *  panel for a deliberate later attempt. */
const MAX_PROVISION_ATTEMPTS = 3;

async function runProvision(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel,
  detected: DetectResult,
  force = false
): Promise<void> {
  const before = detected.status;
  for (let attempt = 1; ; attempt += 1) {
    try {
      await vscode.window.withProgress(
        {
          location: vscode.ProgressLocation.Notification,
          title: "Installing OpenPhysics",
          cancellable: true,
        },
        async (progress, token) => {
          const controller = new AbortController();
          token.onCancellationRequested(() => controller.abort());
          const deps = backendDeps(context, (line) => output.appendLine(line));
          deps.report = (step, detail) => progress.report({ message: `${step}: ${detail}` });
          const state = await provision(deps, { signal: controller.signal, force });
          // Persist the pointer of record once provisioning succeeds.
          const configured = homeOverrideSetting();
          if (!configured) {
            await vscode.workspace
              .getConfiguration("openphysics.backend")
              .update("home", detect(deps).home, vscode.ConfigurationTarget.Global);
          }
          return state;
        }
      );
      const after = finishProvision(context, before, true);
      await announceProvisioned(context, detected, after);
      return;
    } catch (error) {
      finishProvision(context, before, false);
      if (isCancellation(error)) {
        output.appendLine("[bootstrap] cancelled by user");
        void vscode.window.showInformationMessage(
          "OpenPhysics installation cancelled. Resume it any time from the OpenPhysics panel; completed downloads are reused."
        );
        return;
      }
      const message = error instanceof Error ? error.message : String(error);
      // Another process holds the provision lock: waiting is the correct action,
      // so this is not a failure and must not offer a retry that would only lose
      // the race again.
      if (isLockHeld(error)) {
        output.appendLine(`[bootstrap] waiting: ${message}`);
        void vscode.window.showInformationMessage(
          "OpenPhysics setup is already running. This window will pick up the result when it finishes."
        );
        return;
      }
      output.appendLine(`[bootstrap] FAILED: ${message}`);
      const canRetry = attempt < MAX_PROVISION_ATTEMPTS;
      const action = await vscode.window.showErrorMessage(
        canRetry
          ? `OpenPhysics installation failed: ${message}`
          : `OpenPhysics installation failed after ${attempt} attempts: ${message}. `
              + `Use the OpenPhysics panel to try again.`,
        ...(canRetry ? ["Retry", "Show Output"] : ["Show Output"])
      );
      if (action === "Show Output") {
        output.show();
        return;
      }
      // Loop only when a retry was actually on offer: past the cap the dialog
      // carries no Retry button, so nothing may drive another attempt.
      if (!canRetry || action !== "Retry") {
        return;
      }
    }
  }
}

export async function rollbackBackendCommand(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel
): Promise<void> {
  return oneBackendGestureAtATime(() => runRollbackBackend(context, output));
}

async function runRollbackBackend(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel
): Promise<void> {
  const confirmed = await vscode.window.showWarningMessage(
    "Roll OpenPhysics back to the previously installed version?",
    { modal: true },
    "Roll Back"
  );
  if (confirmed !== "Roll Back") {
    return;
  }
  const before = detect(backendDeps(context)).status;
  try {
    await rollback(backendDeps(context, (line) => output.appendLine(line)));
    const after = finishProvision(context, before, true, "rollback");
    void vscode.window.showInformationMessage(
      after.installedVersion
        ? `OpenPhysics rolled back to ${after.installedVersion}.`
        : "OpenPhysics rolled back."
    );
  } catch (error) {
    finishProvision(context, before, false, "rollback");
    void vscode.window.showErrorMessage(
      `OpenPhysics rollback failed: ${error instanceof Error ? error.message : String(error)}`
    );
  }
}

export async function removeBackendCommand(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel
): Promise<void> {
  return oneBackendGestureAtATime(() => runRemoveBackend(context, output));
}

async function runRemoveBackend(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel
): Promise<void> {
  const detected = refreshBackendState(context);
  const confirmed = await vscode.window.showWarningMessage(
    `Remove the OpenPhysics installation at ${detected.home}?`,
    {
      modal: true,
      detail:
        "This removes the downloaded Python runtime, libraries, and tools. "
        + "Your research projects are NOT touched. The extension itself stays installed; "
        + "uninstall it separately from the Extensions view.",
    },
    "Remove"
  );
  if (confirmed !== "Remove") {
    return;
  }
  try {
    const removed = await removeBackend(backendDeps(context));
    refreshBackendState(context);
    void vscode.window.showInformationMessage(`OpenPhysics removed from ${removed}.`);
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    output.appendLine(`[bootstrap] remove failed: ${message}`);
    const action = await vscode.window.showErrorMessage(
      `OpenPhysics: could not remove the installation: ${message}`,
      "Show Output"
    );
    if (action === "Show Output") {
      output.show();
    }
  }
}
