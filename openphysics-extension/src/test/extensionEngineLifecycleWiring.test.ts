import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import test from "node:test";
import { runInNewContext } from "node:vm";
import ts from "typescript";
import { DaemonClientLifecycle } from "../extensionCore";

const source = fs.readFileSync(path.join(process.cwd(), "src", "extension.ts"), "utf8");
const settingsSource = fs.readFileSync(
  path.join(process.cwd(), "src", "panels", "settingsPanel.ts"),
  "utf8",
);
const manifest = JSON.parse(
  fs.readFileSync(path.join(process.cwd(), "package.json"), "utf8"),
);

function section(start: string, end: string): string {
  const from = source.indexOf(start);
  const to = source.indexOf(end, from + start.length);
  assert.notEqual(from, -1, `missing source marker: ${start}`);
  assert.notEqual(to, -1, `missing source marker: ${end}`);
  return source.slice(from, to);
}

test("the stopped latch and a pending spawn both suppress the tick's respawn", () => {
  const tick = section("async function tickConnection", "export function deactivate");
  const latch = tick.indexOf("if (engineStoppedByUser)");
  const inFlight = tick.indexOf("if (manager.spawnInFlight)");
  const firstRefresh = tick.indexOf("await refresh()");
  assert.ok(latch !== -1, "the tick reads the stopped latch");
  assert.ok(inFlight !== -1, "the tick reads the pending-spawn flag");
  assert.ok(latch < firstRefresh, "the latch is read before any reconnect");
  assert.ok(inFlight < firstRefresh, "the pending spawn is read before any reconnect");
});

test("Stop Engine is a registered command that shuts the daemon down and allows another client", async () => {
  assert.match(
    source,
    /vscode\.commands\.registerCommand\("openphysics\.stopDaemon", stopDaemon\)/,
  );
  const stop = section("async function stopDaemon", "async function startFreshDaemon");
  assert.match(stop, /engineStoppedByUser = true/);
  assert.match(stop, /client\.shutdownDaemon\(\)/);
  let requested = false;
  let oldStream: AbortSignal | undefined;
  const incumbent = {
    async shutdownDaemon() { requested = true; },
    async streamEvents(_receive: unknown, signal: AbortSignal) { oldStream = signal; },
  };
  const daemonClient = new DaemonClientLifecycle<typeof incumbent>();
  const stream = (client: typeof incumbent) => daemonClient.startEvents(client, () => {}, () => {});
  daemonClient.replaceClient(incumbent);
  stream(incumbent);
  await runInNewContext(ts.transpile(`${stop}\nstopDaemon();`), {
    daemonClient, engineStoppedByUser: false, engineStopping: false, daemonDownNotified: false,
    output: undefined, state: undefined, treeProvider: undefined,
    skillDiagnosticsCoordinator: undefined, hostStateCoordinator: undefined,
    manager: { stopTarget: () => undefined, ownedPreInitClient: () => undefined, canRequestShutdown: () => true, waitForChecks: async () => {}, waitForStopped: async () => true }, ENGINE_STOP_CONFIRM_MS: 130_000,
    renderStatus: () => {},
  });
  assert.ok(requested);
  assert.equal(daemonClient.client, undefined);
  assert.equal(oldStream?.aborted, true);
  const replacement = { ...incumbent };
  daemonClient.replaceClient(replacement);
  stream(replacement);
  assert.equal(daemonClient.client, replacement);
  assert.ok(daemonClient.hasEventStream);
  assert.match(section("export function deactivate", "const degradedFollowUp"), /daemonClient\.terminate\(\)/);
  assert.equal(source.match(/daemonClient\.terminate\(\)/g)?.length, 1);

  const command = manifest.contributes.commands.find(
    (entry: { command: string }) => entry.command === "openphysics.stopDaemon",
  );
  assert.deepEqual(command, {
    command: "openphysics.stopDaemon",
    title: "OpenPhysics: Stop Engine",
  });
});

test("Stop Engine renders the stopped state only once the engine is gone", () => {
  // The route answers as soon as it has set the shutdown flag; the engine then
  // holds its own shutdown until the compose pass or environment rebuild
  // already writing into the project has settled.
  const stop = section("async function stopDaemon", "async function getClient");
  const waited = stop.indexOf("waitForStopped(ENGINE_STOP_CONFIRM_MS, target, signal)");
  const rendered = stop.indexOf("state?.update({");
  assert.ok(waited !== -1, "the stop waits for the engine to actually be gone");
  assert.ok(rendered !== -1, "the stop still renders the stopped state");
  assert.ok(waited < rendered, "the stopped state is rendered after the wait, not before");
  assert.ok(
    stop.indexOf("engineStopping = true") < waited,
    "the stopping state is shown for the whole wait",
  );
  assert.match(stop, /did not confirm it stopped/);

  // Plain, no warning background: a stop the user asked for is not a fault.
  const status = section("function renderStatus", "function updateStatus");
  assert.match(status, /updateStatus\("OpenPhysics: stopping engine…"\);/);
  assert.ok(
    status.indexOf("if (engineStopping)") < status.indexOf("if (!snapshot?.connected)"),
    "the stopping state outranks disconnected",
  );
});

test("a ready line followed by a failed connection read does not announce a start", async () => {
  const daemonClient = new DaemonClientLifecycle();
  const notices: string[] = [];
  const started = { connectionGeneration: "started" };
  const command = section("async function doStartFreshDaemon", "async function getClient");
  const result = await runInNewContext(ts.transpile(`${command}\ndoStartFreshDaemon(async () => {}, () => true, "started");`), {
    daemonClient, engineStoppedByUser: false, engineStopping: false, output: undefined, treeProvider: {},
    state: { update() {}, snapshot: () => ({}) },
    manager: { resetSpawnBackoff() {}, async startDaemon() { return {}; }, createClient: () => started },
    vscode: { window: { showInformationMessage: (notice: string) => notices.push(notice) } },
  });
  assert.equal(result, false);
  assert.deepEqual(notices, []);
});

test("every status write sets the item's click beside its text and background", () => {
  const update = section("function updateStatus", "function clearHeartbeat");
  assert.equal(update.match(/\bif \(/g)?.length, 1, "one condition, shared by every write");
  assert.match(
    update,
    /if \(statusBar\) \{\s*statusBar\.text = text;\s*statusBar\.backgroundColor = background;\s*statusBar\.command = click \?\? "openphysics\.refresh";\s*\}/,
  );
});

test("while a check blocks, the click opens the Settings panel's Readiness group", () => {
  const click = section("function readinessStatusClick", "const DASHBOARD_STATUS_CLICK");
  assert.match(click, /command: "openphysics\.openSettings",/);
  assert.match(click, /title: "OpenPhysics: Open Settings",/);
  assert.match(click, /arguments: \[readinessFocus\(\)\],/);
  const command = manifest.contributes.commands.find(
    (entry: { command: string }) => entry.command === "openphysics.openSettings",
  );
  assert.equal(command?.title, "OpenPhysics: Open Settings");

  // Passed in renderStatus's blocking branch, and in no other call.
  assert.equal(source.match(/readinessStatusClick\(\)(?!:)/g)?.length, 1);
  const status = section("function renderStatus", "function readinessStatusClick");
  const blocking = status.slice(
    status.indexOf('if (snapshot.readinessOverall === "blocking")'),
    status.indexOf("const counts = snapshot.graphCounts"),
  );
  assert.match(blocking, /readinessStatusClick\(\)/);
});

test("while nothing blocks, the click opens the dashboard", () => {
  assert.match(source, /const DASHBOARD_STATUS_CLICK = "openphysics\.openDashboard";/);
  assert.ok(
    manifest.contributes.commands.some(
      (entry: { command: string }) => entry.command === "openphysics.openDashboard",
    ),
  );
  // Passed in renderStatus's last branch, and in no other call.
  assert.equal(source.match(/DASHBOARD_STATUS_CLICK/g)?.length, 2, "its definition and one use");
  const status = section("function renderStatus", "function readinessStatusClick");
  assert.match(status.slice(status.indexOf("const counts = snapshot.graphCounts")), /DASHBOARD_STATUS_CLICK/);
});

test("the stopping, disconnected and initialize writes and the three at activation pass no click", () => {
  const bare = [
    "OpenPhysics: stopping engine…",
    "OpenPhysics: disconnected",
    "OpenPhysics: initialize project",
    "OpenPhysics: no workspace",
    "OpenPhysics: not a OpenPhysics project",
    "OpenPhysics: finish project setup",
  ];
  for (const text of bare) {
    assert.equal(source.split(`updateStatus("${text}");`).length - 1, 1, text);
  }
  // Those six and renderStatus's two are every write there is.
  assert.equal(source.match(/(?<!function )updateStatus\(/g)?.length, bare.length + 2);
});

test("the status item's states are tried in order, the blocking one on the warning background", () => {
  const status = section("function renderStatus", "function readinessStatusClick");
  const order = [
    "if (engineStopping)",
    "if (!snapshot?.connected)",
    "if (snapshot.health?.initialized === false)",
    'if (snapshot.readinessOverall === "blocking")',
    "const counts = snapshot.graphCounts",
  ].map((marker) => {
    const at = status.indexOf(marker);
    assert.notEqual(at, -1, marker);
    return at;
  });
  assert.deepEqual(order, [...order].sort((a, b) => a - b));
  const blocking = status.slice(order[3], order[4]);
  assert.match(
    blocking,
    /updateStatus\(\s*`\$\(warning\) OpenPhysics: \$\{blocker\?\.label \?\? "setup"\} needs attention`,\s*new vscode\.ThemeColor\("statusBarItem\.warningBackground"\),\s*readinessStatusClick\(\)\s*\);/,
  );
});

test("Open Settings hands its argument to the panel unchanged", () => {
  const open = section("async function openSettings", "async function openSkillWorkshop");
  assert.match(
    open,
    /async function openSettings\(target\?: string \| SettingsFocus\): Promise<void> \{\s*await settingsPanel\?\.open\(target\);\s*\}/,
  );
});

test("Start and Restart clear the latch and the failed-spawn back-off", () => {
  const invoke = section("async function startFreshDaemon", "async function doStartFreshDaemon");
  const restart = section("async function doStartFreshDaemon", "async function getClient");
  assert.match(invoke, /engineStoppedByUser = false/);
  assert.match(invoke, /engineStopping = false/);
  assert.match(restart, /manager\.resetSpawnBackoff\(\)/);
  assert.ok(
    restart.indexOf("manager.resetSpawnBackoff()") < restart.indexOf("manager.startDaemon(startup)"),
    "the back-off is reset before the spawn it would otherwise refuse",
  );
});

test("Settings Diagnostics carries Stop engine beside Restart engine", () => {
  assert.match(settingsSource, />Stop engine<\/button>/);
  assert.match(settingsSource, /vscode\.postMessage\(\{ type: 'stop-daemon' \}\)/);
  assert.match(
    settingsSource,
    /message\?\.type === "stop-daemon"[\s\S]*?executeCommand\("openphysics\.stopDaemon"\)/,
  );
});

test("the startup-timeout setting describes the bind, not the compose", () => {
  const description =
    manifest.contributes.configuration.properties["openphysics.daemon.startupTimeoutMs"]
      .description;
  assert.equal(
    description,
    "How long to wait for a spawned engine to announce itself before warning; "
      + "a short grace period follows before the spawn is abandoned and the child "
      + "terminated. The engine announces itself as soon as it is bound, before "
      + "composing skills.",
  );
});

test("after any install the listener restarts a running engine with the line it is handed", () => {
  const listener = section("onBackendProvisioned(outcome => {", "context.subscriptions.push(");
  const reread = listener.indexOf("const daemonConfig = readDaemonConfig();\n    manager?.setConfig(daemonConfig);");
  assert.notEqual(reread, -1, "the engine's settings are read again, once, and handed to the manager");
  assert.ok(
    reread < listener.indexOf("restartEngineAfterProvision("),
    "ahead of the restart, which spawns from them",
  );
  assert.match(
    listener,
    /const developerInterpreter = Boolean\(\s*vscode\.workspace\.getConfiguration\("openphysics\.daemon"\)\.get<string>\("pythonPath"\)\?\.trim\(\)\s*\);/,
    "a developer's interpreter is a pythonPath holding anything but white space",
  );
  assert.match(
    listener,
    /void restartEngineAfterProvision\(\s*outcome,\s*daemonClient\.client !== undefined && !daemonConfig\.urlOverride,\s*message => startFreshDaemon\(message\),\s*developerInterpreter,\s*\);/,
    "a window attached through the developer's URL override holds no engine of its own",
  );
  assert.match(
    source,
    /urlOverride: readMachineScopedUrlOverride\(\s*config\.inspect<string>\("urlOverride"\)\s*\),/,
    "the override is the machine-scoped read the manager's config carries",
  );
  assert.match(
    source,
    /async function restartDaemon\(\): Promise<void> \{\s*await startFreshDaemon\(ENGINE_RESTARTED_MESSAGE\);\s*\}/,
    "Restart Engine takes its line from the module that owns it",
  );
  for (const line of [
    "OpenPhysics engine restarted.",
    "OpenPhysics engine restarted on the installed version.",
    "OpenPhysics engine restarted on the updated backend.",
  ]) {
    assert.equal(source.includes(`"${line}"`), false, line);
  }
});

test("guard: deactivate returns the checker disposal promise to the extension host", () => {
  const body = section("export function deactivate", "const degradedFollowUp").replace("export ", "");
  const checker = Promise.resolve();
  const result = runInNewContext(ts.transpile(body + "\ndeactivate()"), {
    manager: { dispose: () => checker }, clearHeartbeat() {}, clearRefreshTimer() {},
    lifecycleRunner: { cancel() {} }, daemonClient: new DaemonClientLifecycle(),
    degradedFollowUp: { dispose() {} }, hostStateCoordinator: undefined, skillDiagnosticsCoordinator: undefined,
    globalDisposables: [],
  });
  assert.equal(result, checker);
});

test("Start reports the failed read of the connection it selected", async () => {
  const daemonClient = new DaemonClientLifecycle();
  const reason = "The engine health request returned HTTP 503 without a usable answer.";
  const notices: string[] = [];
  const command = section("async function doStartFreshDaemon", "async function getClient");
  const result = await runInNewContext(ts.transpile(command + "\ndoStartFreshDaemon(async () => {}, () => true, 'connected', false);"), {
    daemonClient, engineStoppedByUser: false, engineStopping: false, output: undefined,
    treeProvider: { refresh() {} }, renderStatus() {},
    state: { snapshot: () => ({ lastError: reason }), markDisconnected() {} },
    manager: { resetSpawnBackoff() {}, async connectOrStart() { return {}; }, createClient: () => ({}) },
    vscode: { window: { showErrorMessage: (msg: string) => notices.push(msg) } },
    classifyRestartFailure: () => ({ retainIncumbent: false }), formatError: (e: Error) => e.message,
    hostStateCoordinator: undefined, skillDiagnosticsCoordinator: undefined,
  });
  assert.equal(result, false);
  assert.deepEqual(notices, ["OpenPhysics engine failed to start: " + reason]);
});
