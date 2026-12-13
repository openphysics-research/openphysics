// Importing the vscode double first installs the `require("vscode")` hook before
// backendSetup (which imports vscode) is loaded below.
import { resetVscodeMock, responses, recorded, contextKeys, configStore, vscodeMock } from "./vscodeMock";
import {
  announceProvisioned,
  chooseInstallLocationCommand,
  ENGINE_RESTARTED_AFTER_INSTALL_MESSAGE,
  ENGINE_RESTARTED_MESSAGE,
  finishProvision,
  showAuthoringPostponeDialog,
  noticeSuffix,
  onBackendProvisioned,
  ProvisionOutcome,
  refreshBackendState,
  restartEngineAfterProvision,
  rollbackBackendCommand,
  getBackendState,
  onBackendStateChanged,
  showBackendUpdateToast,
  setupBackendCommand,
  restoreAuthoringBackup,
  restoreAuthoringBackupCommand,
} from "../backendSetup";
import { makeContext, tmpDir, writeBundledPayload, writeInstalledBackend } from "./backendFixture";
import { RELEASE_NOTES_COMMAND, RELEASE_NOTES_SEEN_KEY } from "../releaseNotes";
import type { DetectResult } from "../bootstrap/backend";

import { strict as assert } from "node:assert";
import { test } from "node:test";
import * as path from "node:path";
import * as fs from "node:fs";
import type * as vscode from "vscode";

// ---- choose-location ---------------------------------------------------------

test("choose-location stores <picked>/openphysics at global scope", async () => {
  resetVscodeMock();
  responses.showOpenDialog.push([{ fsPath: "/home/me/research" }]);
  await chooseInstallLocationCommand(makeContext(tmpDir()));
  const update = recorded.configUpdates.find((u) => u.key === "home");
  assert.ok(update, "the install home should be written");
  assert.equal(update!.section, "openphysics.backend");
  assert.equal(update!.value, path.join("/home/me/research", "openphysics"));
  assert.equal(update!.target, vscodeMock.ConfigurationTarget.Global);
});

test("choose-location writes nothing when the picker is cancelled", async () => {
  resetVscodeMock();
  // no showOpenDialog response queued → the mock returns undefined (cancel)
  await chooseInstallLocationCommand(makeContext(tmpDir()));
  assert.equal(recorded.configUpdates.length, 0);
});

// ---- authoring-edit postpone gating ------------------------------------------

test("authoring postpone: only 'Upgrade anyway' proceeds; every other choice postpones", async () => {
  resetVscodeMock();
  const output = vscodeMock.window.createOutputChannel() as unknown as vscode.OutputChannel;
  const status = { applicable: true, clean: false, modified: ["skill-source/a.md", "skill-source/b.md"] };

  responses.showWarningMessage.push("Upgrade anyway");
  assert.equal(await showAuthoringPostponeDialog(status, undefined, output), true, "explicit upgrade proceeds");

  responses.showWarningMessage.push("Show edits");
  assert.equal(await showAuthoringPostponeDialog(status, undefined, output), false, "'Show edits' postpones");
  assert.ok(recorded.outputLines.some((l) => l.includes("skill-source/a.md")), "edited files are listed to output");

  // dismissed (Esc) → undefined → postpone, never swap
  assert.equal(await showAuthoringPostponeDialog(status, undefined, output), false, "dismiss postpones");
});

// ---- update-notice severity surfacing ----------------------------------------

test("update-notice severity gate: important/critical surface; info/none stay silent", () => {
  assert.equal(noticeSuffix(undefined), "");
  assert.equal(noticeSuffix({ severity: "info", title: "T", body: "B" }), "");
  assert.match(noticeSuffix({ severity: "important", title: "Heads up", body: "read me" }), /Heads up: read me/);
  assert.match(noticeSuffix({ severity: "critical", title: "Heads up", body: "read me" }), /Heads up: read me/);
});

test("authoring postpone dialog escalates a critical update notice in its detail", async () => {
  resetVscodeMock();
  const output = vscodeMock.window.createOutputChannel() as unknown as vscode.OutputChannel;
  const status = { applicable: true, clean: false, modified: ["x.md"] };
  responses.showWarningMessage.push(undefined);
  await showAuthoringPostponeDialog(
    status,
    { severity: "critical", title: "Security fix", body: "update now" },
    output
  );
  const options = recorded.showWarningMessage.at(-1)?.[1] as { detail?: string } | undefined;
  assert.match(String(options?.detail), /Security fix: update now/);
});

// ---- backendState → context keys ---------------------------------------------

test("refreshBackendState publishes the backend status to the welcome-view context keys", () => {
  resetVscodeMock();
  let published: string | undefined;
  onBackendStateChanged((s) => {
    published = s.status;
  });
  const result = refreshBackendState(makeContext(tmpDir())); // no bundled payload → no-payload
  assert.equal(result.status, "no-payload");
  assert.equal(getBackendState()?.status, "no-payload");
  assert.equal(contextKeys.get("openphysics.backendState"), "no-payload");
  assert.equal(contextKeys.get("openphysics.backendHealthy"), false);
  assert.equal(contextKeys.get("openphysics.backendAttention"), false);
  assert.equal(published, "no-payload");
});

test("refreshBackendState marks an available update as backend attention", () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.8");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  const result = refreshBackendState(makeContext(root));
  assert.equal(result.status, "update");
  assert.equal(contextKeys.get("openphysics.backendState"), "update");
  assert.equal(contextKeys.get("openphysics.backendHealthy"), false);
  assert.equal(contextKeys.get("openphysics.backendAttention"), true);
});

test("extension update toast appears once per frontend version and opens backend setup", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.8");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  const context = makeContext(root);
  const update = refreshBackendState(context);

  responses.showInformationMessage.push("Upgrade backend");
  await showBackendUpdateToast(context, update);

  assert.equal(recorded.showInformationMessage.length, 1);
  assert.match(String(recorded.showInformationMessage[0][0]), /extension was updated to 9\.9\.10/);
  assert.match(String(recorded.showInformationMessage[0][0]), /backend is still 9\.9\.8/);
  const upgrade = recorded.executeCommand.find(([command]) => command === "openphysics.setupBackend");
  assert.ok(upgrade, "the toast action runs the setup command");
  assert.deepEqual(
    upgrade![1],
    { onlyIfOutdated: true },
    "and carries the mismatch intent, so a press after the dashboard's upgrade landed does nothing"
  );

  await showBackendUpdateToast(context, update);
  assert.equal(recorded.showInformationMessage.length, 1, "the same frontend version does not nag");

  writeBundledPayload(root, "9.9.11");
  await showBackendUpdateToast(context, refreshBackendState(context));
  assert.equal(recorded.showInformationMessage.length, 2, "a later frontend update gets one toast");
});

// ---- provision completion -----------------------------------------------------

test("every provision completion republishes the backend state; only success announces one", () => {
  resetVscodeMock();
  const announced: ProvisionOutcome[] = [];
  onBackendProvisioned((outcome) => announced.push(outcome));
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10"); // the update landed
  configStore.set("openphysics.backend", new Map([["home", home]]));

  const after = finishProvision(makeContext(root), "update", true);
  assert.equal(after.status, "healthy", "the completion re-reads the installation");
  assert.equal(getBackendState()?.status, "healthy", "the panel's copy is refreshed, not stale");
  assert.equal(contextKeys.get("openphysics.backendAttention"), false);
  assert.deepEqual(
    announced.map((o) => o.before),
    ["update"],
    "the completed provision is announced with the status it started from"
  );

  // A failed attempt still republishes: whatever is on disk now is what shows.
  contextKeys.clear();
  finishProvision(makeContext(root), "update", false);
  assert.equal(contextKeys.get("openphysics.backendState"), "healthy");
  assert.equal(announced.length, 1, "a failure announces nothing");
});

test("a finished install publishes backendHealthy, so the walkthrough step advances", () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  configStore.set("openphysics.backend", new Map([["home", home]]));

  // Before the install there is nothing under `home`: the step's context key is
  // published false, so the walkthrough shows the step outstanding.
  refreshBackendState(makeContext(root));
  assert.equal(contextKeys.get("openphysics.backendHealthy"), false);

  // The provision lands, and its completion path republishes the state. This is
  // the key `openphysics.step.backend` lists as its completionEvent
  // (`onContext:openphysics.backendHealthy`), so it must flip on completion
  // without waiting for another activation.
  writeInstalledBackend(home, "9.9.10");
  const after = finishProvision(makeContext(root), "fresh", true);
  assert.equal(after.status, "healthy");
  assert.equal(contextKeys.get("openphysics.backendHealthy"), true);
});

test("a completed update restarts a running engine; so does a fresh install under one", async () => {
  const outcome = (before: ProvisionOutcome["before"]): ProvisionOutcome => ({
    before,
    after: { status: "healthy", detail: "", home: "/tmp/openphysics" },
  });
  let restarts = 0;
  const restart = async (): Promise<boolean> => {
    restarts += 1;
    return true;
  };

  assert.equal(await restartEngineAfterProvision(outcome("update"), true, restart), true);
  assert.equal(restarts, 1, "the engine running the replaced version is restarted");

  assert.equal(await restartEngineAfterProvision(outcome("downgrade"), true, restart), true);
  assert.equal(restarts, 2, "a reinstall to an older version swaps under the engine too");

  assert.equal(await restartEngineAfterProvision(outcome("fresh"), true, restart), true);
  assert.equal(await restartEngineAfterProvision(outcome("incomplete"), true, restart), true);
  assert.equal(restarts, 4, "same-version native repair replaces the image cached by a running engine");
  assert.equal(await restartEngineAfterProvision(outcome("update"), false, restart), false);
  assert.equal(await restartEngineAfterProvision(outcome("incomplete"), false, restart), false);
  assert.equal(restarts, 4, "no engine to replace: the post-install flow is untouched");
});

test("a reinstall of the installed version and a rollback begun at it restart a running engine; nothing restarts without one", async () => {
  const outcome = (
    before: ProvisionOutcome["before"],
    operation?: ProvisionOutcome["operation"],
  ): ProvisionOutcome => ({
    before,
    after: { status: "healthy", detail: "", home: "/tmp/openphysics" },
    ...(operation ? { operation } : {}),
  });
  let restarts = 0;
  const restart = async (): Promise<boolean> => {
    restarts += 1;
    return true;
  };

  assert.equal(await restartEngineAfterProvision(outcome("healthy"), true, restart), true);
  assert.equal(restarts, 1, "a reinstall of the installed version swaps under the engine");
  assert.equal(
    await restartEngineAfterProvision(outcome("healthy", "rollback"), true, restart),
    true,
  );
  assert.equal(restarts, 2, "a rollback begun at a healthy install replaces the running pair");

  for (const before of ["update", "downgrade", "fresh", "incomplete", "healthy"] as const) {
    assert.equal(await restartEngineAfterProvision(outcome(before), false, restart), false, before);
    assert.equal(
      await restartEngineAfterProvision(outcome(before, "rollback"), false, restart),
      false,
      `${before}, a rollback`,
    );
  }
  assert.equal(restarts, 2, "no engine to replace: nothing restarts");
});

test("each restart is handed its line: the installed version's, or the plain one for a developer's interpreter", async () => {
  const outcome = (before: ProvisionOutcome["before"]): ProvisionOutcome => ({
    before,
    after: { status: "healthy", detail: "", home: "/tmp/openphysics" },
  });
  const handed: string[] = [];
  const restart = async (message: string): Promise<boolean> => {
    handed.push(message);
    return true;
  };

  for (const before of ["update", "downgrade", "fresh", "incomplete", "healthy"] as const) {
    await restartEngineAfterProvision(outcome(before), true, restart);
  }
  await restartEngineAfterProvision(outcome("update"), true, restart, false);
  assert.deepEqual(
    handed,
    Array(6).fill("OpenPhysics engine restarted on the installed version."),
    "the fourth argument left out reads as no developer's interpreter",
  );
  assert.equal(ENGINE_RESTARTED_AFTER_INSTALL_MESSAGE, "OpenPhysics engine restarted on the installed version.");

  handed.length = 0;
  await restartEngineAfterProvision(outcome("update"), true, restart, true);
  await restartEngineAfterProvision(outcome("healthy"), true, restart, true);
  assert.deepEqual(handed, ["OpenPhysics engine restarted.", "OpenPhysics engine restarted."]);
  assert.equal(ENGINE_RESTARTED_MESSAGE, "OpenPhysics engine restarted.");
});

test("a rejecting restart resolves false instead of escaping the void caller", async () => {
  const rejecting = () => Promise.reject(new Error("spawn failed"));
  const updateOutcome: ProvisionOutcome = {
    before: "update",
    after: { status: "healthy", detail: "", home: "/tmp/openphysics" },
  };
  assert.equal(
    await restartEngineAfterProvision(updateOutcome, true, rejecting),
    false
  );
});

test("a successful rollback publishes the restored native pair and restarts its running engine", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10");
  const previousHome = tmpDir();
  writeInstalledBackend(previousHome, "9.9.9");
  writeRestoreStub(previousHome, { ok: true, version: "9.9.9" });
  for (const [environment, image] of [[home, "new native"], [previousHome, "old native"]]) {
    const nativeDir = path.join(environment, "venv", "native");
    fs.mkdirSync(nativeDir, { recursive: true });
    fs.writeFileSync(path.join(nativeDir, "layout-native"), image);
  }
  fs.renameSync(path.join(previousHome, "venv"), path.join(home, "venv.prev"));
  configStore.set("openphysics.backend", new Map([["home", home]]));
  responses.showWarningMessage.push("Roll Back");
  const outcomes: ProvisionOutcome[] = [];
  let restart: Promise<boolean> | undefined;
  let restarts = 0;
  onBackendProvisioned((outcome) => {
    if (outcome.after.home !== home) {
      return;
    }
    outcomes.push(outcome);
    restart = restartEngineAfterProvision(outcome, true, async () => {
      restarts += 1;
      assert.equal(fs.readFileSync(path.join(home, "venv", "native", "layout-native"), "utf8"), "old native");
      return true;
    });
  });

  await rollbackBackendCommand(makeContext(root), silentOutput());
  assert.equal(await restart, true);
  assert.equal(restarts, 1, "the restored image is reloaded by the running daemon");
  assert.equal(outcomes.length, 1);
  assert.equal(outcomes[0].operation, "rollback");
  assert.equal(outcomes[0].before, "healthy");
  assert.equal(outcomes[0].after.installedVersion, "9.9.9");
  assert.equal(getBackendState()?.installedVersion, "9.9.9");
  assert.match(String(recorded.showInformationMessage.at(-1)?.[0]), /rolled back to 9\.9\.9/);
  assert.equal(await restartEngineAfterProvision(outcomes[0], false, async () => {
    throw new Error("there is no running engine to restart");
  }), false);
});

test("failed or declined rollback publishes no successful environment replacement", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  const outcomes: ProvisionOutcome[] = [];
  onBackendProvisioned((outcome) => outcomes.push(outcome));
  await rollbackBackendCommand(makeContext(root), silentOutput());
  assert.equal(outcomes.length, 0, "declining rollback replaces nothing");
  responses.showWarningMessage.push("Roll Back");
  await rollbackBackendCommand(makeContext(root), silentOutput());
  assert.equal(outcomes.length, 0, "a missing rollback environment must not announce success");
  assert.match(String(recorded.showErrorMessage.at(-1)?.[0]), /no previous backend environment/);
  assert.equal(getBackendState()?.installedVersion, "9.9.10");
});

// ---- duplicate gestures and bounded retry ------------------------------------

/** A provision that cannot succeed here (the fixture's wheel is a stub), which is
 *  what drives the failure dialog these tests are about. */
function updateScenario(): vscode.ExtensionContext {
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.8");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  return makeContext(root);
}

function silentOutput(): vscode.OutputChannel {
  return { appendLine: () => undefined, show: () => undefined } as unknown as vscode.OutputChannel;
}

test("a duplicate gesture is suppressed: one confirmation, and no lock contention", async () => {
  resetVscodeMock();
  const context = updateScenario();
  responses.showInformationMessage.push("Update", "Update");
  for (let i = 0; i < 20; i += 1) {
    responses.showErrorMessage.push("Retry");
  }

  await Promise.all([
    setupBackendCommand(context, silentOutput()),
    setupBackendCommand(context, silentOutput()),
  ]);

  const modals = recorded.showInformationMessage.filter(
    (call) => (call[1] as { modal?: boolean } | undefined)?.modal === true
  );
  assert.equal(modals.length, 1, "the second click must not stack another confirmation");
});

test("retry is bounded: the last dialog drops the Retry button and stops the loop", async () => {
  resetVscodeMock();
  const context = updateScenario();
  responses.showInformationMessage.push("Update");
  for (let i = 0; i < 20; i += 1) {
    responses.showErrorMessage.push("Retry");
  }

  await setupBackendCommand(context, silentOutput());

  assert.equal(recorded.showErrorMessage.length, 3, "three attempts, not an unbounded cascade");
  assert.deepEqual(recorded.showErrorMessage[0].slice(1), ["Retry", "Show Output"]);
  assert.deepEqual(
    recorded.showErrorMessage[2].slice(1),
    ["Show Output"],
    "the final dialog offers no retry, so a stale answer cannot drive another attempt"
  );
});

// ---- the ready toast and the release notes -------------------------------------

function detectResult(over: Partial<DetectResult>): DetectResult {
  return {
    status: "healthy",
    detail: "",
    home: "/backend",
    bundledVersion: "9.9.10",
    installedVersion: "9.9.10",
    ...over,
  };
}

/** The toast's answer is consumed off the main path; let it land. */
const settle = () => new Promise<void>((resolve) => setImmediate(resolve));

test("a landed update's ready toast carries What's new, and choosing it opens the release notes", async () => {
  resetVscodeMock();
  const context = makeContext(tmpDir());
  responses.showInformationMessage.push("What's new");

  await announceProvisioned(
    context,
    detectResult({ status: "update", installedVersion: "9.9.8" }),
    detectResult({})
  );
  await settle();

  assert.deepEqual(recorded.showInformationMessage[0], ["OpenPhysics 9.9.10 is ready.", "What's new"]);
  assert.deepEqual(
    recorded.executeCommand.filter((call) => call[0] === RELEASE_NOTES_COMMAND),
    [[RELEASE_NOTES_COMMAND]]
  );
  assert.equal(
    context.globalState.get(RELEASE_NOTES_SEEN_KEY),
    undefined,
    "the toast records nothing — reading the notes is what does"
  );
});

test("a resumed interrupted update is announced as an update; a resumed reinstall is not", async () => {
  resetVscodeMock();
  await announceProvisioned(
    makeContext(tmpDir()),
    detectResult({ status: "incomplete", installedVersion: "9.9.8" }),
    detectResult({})
  );
  assert.deepEqual(recorded.showInformationMessage[0], ["OpenPhysics 9.9.10 is ready.", "What's new"]);

  resetVscodeMock();
  await announceProvisioned(
    makeContext(tmpDir()),
    detectResult({ status: "incomplete", installedVersion: "9.9.10" }),
    detectResult({})
  );
  assert.deepEqual(recorded.showInformationMessage[0], ["OpenPhysics 9.9.10 is ready."]);
});

test("a first install records its version as read and its ready toast carries no button", async () => {
  for (const before of [
    detectResult({ status: "fresh", installedVersion: undefined }),
    detectResult({ status: "incomplete", installedVersion: undefined }),
  ]) {
    resetVscodeMock();
    const context = makeContext(tmpDir());
    await announceProvisioned(context, before, detectResult({}));
    assert.deepEqual(recorded.showInformationMessage[0], ["OpenPhysics 9.9.10 is ready."]);
    assert.equal(
      context.globalState.get(RELEASE_NOTES_SEEN_KEY),
      "9.9.10",
      `${before.status}: a first-run user gets the walkthrough, not the notes`
    );
  }
});

test("a downgrade's ready toast carries no What's new and records nothing, resumed or not", async () => {
  // An interrupted downgrade resumes as `incomplete`, still naming the higher
  // version it was replacing: the direction is in the versions, not the status.
  for (const status of ["downgrade", "incomplete"] as const) {
    resetVscodeMock();
    const context = makeContext(tmpDir());
    await announceProvisioned(
      context,
      detectResult({ status, installedVersion: "9.9.12" }),
      detectResult({})
    );
    assert.deepEqual(recorded.showInformationMessage[0], ["OpenPhysics 9.9.10 is ready."], status);
    assert.equal(context.globalState.get(RELEASE_NOTES_SEEN_KEY), undefined, status);
  }
});

// ---- the duplicated mismatch affordances --------------------------------------

/** The two halves agree: what the activation toast and the dashboard's mismatch
 *  row both find once either one's upgrade has landed. */
function matchedScenario(): vscode.ExtensionContext {
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  return makeContext(root);
}

test("a mismatch press stops on a backend that already matches; a panel gesture still offers the reinstall", async () => {
  resetVscodeMock();
  const context = matchedScenario();

  await setupBackendCommand(context, silentOutput(), { onlyIfOutdated: true });

  assert.deepEqual(recorded.showInformationMessage, [], "nothing is offered over a landed upgrade");
  assert.equal(recorded.showErrorMessage.length, 0, "and nothing is rebuilt");

  // The palette / side-panel gesture carries no such intent: on a healthy
  // backend it is a repair request, so the reinstall offer stands.
  responses.showInformationMessage.push("Close");
  await setupBackendCommand(context, silentOutput());
  assert.match(String(recorded.showInformationMessage[0]?.[0]), /already installed/);
});

test("a mismatch press on a still-stale backend confirms and provisions as before", async () => {
  resetVscodeMock();
  const context = updateScenario();
  responses.showInformationMessage.push("Update");
  responses.showErrorMessage.push("Show Output");

  await setupBackendCommand(context, silentOutput(), { onlyIfOutdated: true });

  const modals = recorded.showInformationMessage.filter(
    (call) => (call[1] as { modal?: boolean } | undefined)?.modal === true
  );
  assert.equal(modals.length, 1, "the update confirmation is untouched");
  assert.equal(recorded.showErrorMessage.length, 1, "and the confirmed update reaches provisioning");
});

test("a mismatch press while a gesture runs says so and starts nothing", async () => {
  resetVscodeMock();
  const context = updateScenario();
  // The busy notice takes the first queued answer (it carries no buttons); the
  // running gesture's modal takes the "Update".
  responses.showInformationMessage.push(undefined, "Update");
  responses.showErrorMessage.push("Show Output");

  const running = setupBackendCommand(context, silentOutput());
  const second = setupBackendCommand(context, silentOutput(), { onlyIfOutdated: true });
  await Promise.all([running, second]);

  assert.ok(
    recorded.showInformationMessage.some(
      (call) => call[0] === "An OpenPhysics backend action is already running."
    ),
    "the press is answered rather than dropped: its surface shows no progress of its own"
  );
  const modals = recorded.showInformationMessage.filter(
    (call) => (call[1] as { modal?: boolean } | undefined)?.modal === true
  );
  assert.equal(modals.length, 1, "no second confirmation stacked behind the first");
  assert.equal(recorded.showErrorMessage.length, 1, "one provision attempt, not two");
});

// Whether `force` actually rebuilds is pinned at the provision() level, where a
// working venv can be built and its selfcheck really passes
// (bootstrapBackend.test.ts). What this covers is the wiring above it: the
// Reinstall click reaching provisioning at all, rather than being dropped by the
// healthy-status branch.
test("an explicit Reinstall on a healthy backend still reaches provisioning", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10"); // same version: detect() reports healthy
  configStore.set("openphysics.backend", new Map([["home", home]]));
  responses.showInformationMessage.push("Reinstall");

  await setupBackendCommand(makeContext(root), silentOutput());

  assert.ok(
    recorded.showErrorMessage.length > 0,
    "the rebuild must be attempted, not silently skipped as already-current"
  );
});

test("declining the Reinstall prompt provisions nothing", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  responses.showInformationMessage.push("Close");

  await setupBackendCommand(makeContext(root), silentOutput());

  assert.equal(
    recorded.showErrorMessage.length,
    0,
    "a declined prompt is not consent: nothing is rebuilt"
  );
});

test("the install location cannot be changed while a provision is running", async () => {
  resetVscodeMock();
  const context = updateScenario();
  responses.showInformationMessage.push("Update");
  responses.showErrorMessage.push("Show Output");
  responses.showOpenDialog.push([{ fsPath: "/tmp/somewhere-else" }]);

  const installing = setupBackendCommand(context, silentOutput());
  const moving = chooseInstallLocationCommand(context);
  await Promise.all([installing, moving]);

  assert.equal(
    recorded.showOpenDialog.length,
    0,
    "the picker never opens mid-install: the destination is an input to the run"
  );
  assert.equal(
    recorded.configUpdates.filter((u) => u.key === "home").length,
    0,
    "so the setting and the panel cannot describe a home the install is not using"
  );
});

// ---- authoring restore -------------------------------------------------------

/** Replace the fixture's inert python stub with an executable that echoes the
 *  JSON the daemon's `--authoring-restore` prints, so the restore path is
 *  exercised end to end (spawn → parse → notify) rather than mocked away. */
function writeRestoreStub(home: string, payload: unknown): void {
  const binDir = path.join(home, "venv", "bin");
  fs.mkdirSync(binDir, { recursive: true });
  const stub = path.join(binDir, "python");
  fs.writeFileSync(stub, `#!/bin/sh\ncat <<'JSON'\n${JSON.stringify(payload)}\nJSON\n`);
  fs.chmodSync(stub, 0o755);
}

test("authoring restore reports the restored count and logs the raw daemon output", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10");
  writeRestoreStub(home, {
    restored: ["skill-source/roles/calculator.md", "skill-source/schemas/x.json"],
    skipped: [],
    package_root: "/site-packages/openphysics",
  });
  configStore.set("openphysics.backend", new Map([["home", home]]));
  const output = vscodeMock.window.createOutputChannel() as unknown as vscode.OutputChannel;

  await restoreAuthoringBackup(makeContext(root), output, "/backups/9.9.9-stamp");

  const message = String((recorded.showInformationMessage[0] as unknown[])[0]);
  assert.match(message, /Restored 2 authoring file\(s\)/);
  assert.ok(
    recorded.outputLines.some((l) => l.includes("skill-source/roles/calculator.md")),
    "the daemon's JSON is logged to the output channel"
  );
});

test("authoring restore surfaces skipped files without claiming success for them", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10");
  writeRestoreStub(home, {
    restored: ["skill-source/a.md"],
    skipped: [{ path: "elsewhere.py", reason: "outside skill-source/" }],
    package_root: "/site-packages/openphysics",
  });
  configStore.set("openphysics.backend", new Map([["home", home]]));
  const output = vscodeMock.window.createOutputChannel() as unknown as vscode.OutputChannel;

  await restoreAuthoringBackup(makeContext(root), output, "/backups/dir");

  const message = String((recorded.showInformationMessage[0] as unknown[])[0]);
  assert.match(message, /Restored 1 authoring file\(s\)/);
  assert.match(message, /1 skipped/);
  assert.ok(
    recorded.outputLines.some((l) => l.includes("skipped elsewhere.py")),
    "each skipped path and its reason reach the output channel"
  );
});

test("authoring restore says so when the backup held nothing to restore", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10");
  writeRestoreStub(home, { restored: [], skipped: [], package_root: "/x" });
  configStore.set("openphysics.backend", new Map([["home", home]]));
  const output = vscodeMock.window.createOutputChannel() as unknown as vscode.OutputChannel;

  await restoreAuthoringBackup(makeContext(root), output, "/backups/empty");

  const message = String((recorded.showInformationMessage[0] as unknown[])[0]);
  assert.match(message, /No authoring files were restored/);
});

test("authoring restore command does nothing when the folder picker is cancelled", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  const output = vscodeMock.window.createOutputChannel() as unknown as vscode.OutputChannel;

  // no showOpenDialog response queued → the mock returns undefined (cancel)
  await restoreAuthoringBackupCommand(makeContext(root), output);

  assert.equal(recorded.showInformationMessage.length, 0, "nothing is restored on cancel");
  assert.equal(recorded.showErrorMessage.length, 0);
});
