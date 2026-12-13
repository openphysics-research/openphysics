import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import test from "node:test";

const source = fs.readFileSync(path.join(process.cwd(), "src", "extension.ts"), "utf8");
const attributionSource = fs.readFileSync(
  path.join(process.cwd(), "src", "panels", "attributionPanel.ts"),
  "utf8",
);

function sectionIn(fullSource: string, start: string, end: string): string {
  const from = fullSource.indexOf(start);
  const to = fullSource.indexOf(end, from + start.length);
  assert.notEqual(from, -1, `missing source marker: ${start}`);
  assert.notEqual(to, -1, `missing source marker: ${end}`);
  return fullSource.slice(from, to);
}

function section(start: string, end: string): string {
  return sectionIn(source, start, end);
}

test("activation offers the backend upgrade after its action command is registered", () => {
  const command = 'vscode.commands.registerCommand("openphysics.setupBackend"';
  const toast = "void showBackendUpdateToast(context, initialBackendState)";
  assert.match(source, /showBackendUpdateToast,/);
  assert.ok(source.indexOf(command) < source.indexOf(toast));
});

test("extension shell owns one detached guarded composite host-state adapter", () => {
  const adapter = section(
    "hostStateCoordinator = createHostStateCoordinator",
    "eventPolicy = new ExtensionEventPolicyController",
  );
  assert.equal(source.match(/\.readiness\(/g)?.length, 1);
  assert.equal(source.match(/\.capabilities\(/g)?.length, 1);
  assert.match(adapter, /loadReadiness: \(client, options\) => client\.readiness\(options\)/);
  assert.match(adapter, /loadCapabilities: client => client\.capabilities\(\)/);
  assert.match(adapter, /currentHostStateClientSnapshot/);
  assert.match(source, /scheduleHostState: \(\) => hostStateCoordinator\?\.schedule\(\)/);

  const refresh = section("async function doRefresh", "function publishHostState");
  assert.doesNotMatch(refresh, /invalidateSkillDiagnosticsScopes\(/);
  assert.ok(
    refresh.indexOf("await Promise.all([") < refresh.indexOf("eventPolicy?.fastLifecycleCompleted()"),
    "slow scheduling follows fast panel fan-out",
  );
  assert.match(
    refresh,
    /scopedClientProvider\.runPanelFanout\(\(\) => attributionPanel\?\.refreshFast\(\)/,
  );
  assert.match(
    refresh,
    /scopedClientProvider\.runPanelFanout\(\(\) => projectPanel\?\.refresh\(\)/,
  );

  const settingsFast = section("prepareSettingsFast: async", "prepareSkillLibraryFast: async");
  assert.match(settingsFast, /attributionPanel\?\.refreshFast\(\)/);
  assert.match(settingsFast, /projectPanel\?\.refresh\(\)\.catch\(/);
  assert.doesNotMatch(settingsFast, /attributionPanel\?\.refresh\(\)/);
  const attributionFast = sectionIn(
    attributionSource,
    "async refreshFast(): Promise<void>",
    "async refresh(): Promise<void>",
  );
  assert.match(attributionFast, /performFastRefresh\(\)/);
  assert.doesNotMatch(
    attributionFast,
    /ensureHostState|hostDependencies|publishHostState|scheduleHostState/,
  );

  const providerStatus = section("async function showProviderStatus", "async function runProviderSetupAction");
  assert.ok(
    providerStatus.indexOf("hostStateCoordinator?.ensure()")
      < providerStatus.indexOf("state?.snapshot()"),
  );

  const deactivate = section("export function deactivate", "const degradedFollowUp");
  assert.ok(deactivate.indexOf("hostStateCoordinator?.dispose()")
    < deactivate.indexOf("lifecycleRunner.cancel()"));
  assert.ok(deactivate.indexOf("hostStateCoordinator?.dispose()")
    < deactivate.indexOf("daemonClient.terminate()"));
});

test("Wizard lifecycle callbacks suppress only lifecycle host scheduling", () => {
  const wizard = section("wizardPanel = new WizardPanel", "async function finishSetup");
  const initialized = section("onInitialized: async", "onCompleted: async");
  assert.match(initialized, /runWithWizardLifecycleHostScheduleSuppressed\(async \(\) =>/);
  assert.match(initialized, /completeProjectActivation\(/);
  assert.match(initialized, /await refresh\(\)/);

  const completed = wizard.slice(wizard.indexOf("onCompleted: async"));
  assert.match(completed, /runWithWizardLifecycleHostScheduleSuppressed\(refresh\)/);
  assert.ok(
    completed.indexOf("runWithWizardLifecycleHostScheduleSuppressed(refresh)")
      < completed.indexOf("await openDashboard()"),
    "suppression wraps refresh only, not the remaining completion UX",
  );

  const lifecycleSuppression = section(
    "async function runWithWizardLifecycleHostScheduleSuppressed",
    "async function finishSetup",
  );
  assert.match(lifecycleSuppression, /runWithLifecycleHostScheduleSuppressed\(run\)/);
});

test("the ambient state_changed refresh owns no host-state schedule", () => {
  // Agent traffic moves the DB/WAL/config mtimes constantly, so this is the
  // path that used to put readiness + capabilities back on the wire every ~30 s
  // for the length of a session. It refreshes the fast state and stops there.
  const ambient = section("function scheduleAmbientRefresh", "function clearRefreshTimer");
  assert.match(ambient, /runWithLifecycleHostScheduleSuppressed\(refresh\)/);
  assert.doesNotMatch(ambient, /scheduleHostState|hostStateCoordinator/);
});

test("shared host dependencies and post-state fan-out reach all migrated panels", () => {
  const dependencies = section("const hostStateDependencies", "async function refresh");
  assert.match(dependencies, /hostStateProvider: \(\) => state!\.snapshot\(\)\.host/);
  assert.match(dependencies, /ensureHostState: \(\) => hostStateCoordinator\?\.ensure\(\)/);
  assert.match(dependencies, /rescanHostState: \(\) => hostStateCoordinator\?\.rescan\(\)/);
  assert.match(dependencies, /invalidateHostState: reason => hostStateCoordinator\?\.invalidate\(reason\)/);
  assert.match(dependencies, /scheduleHostState: \(\) => hostStateCoordinator\?\.schedule\(\)/);

  const settings = section("settingsPanel = new SettingsPanel", "skillWorkshopPanel =");
  assert.match(settings, /hostStateDependencies/);
  const attribution = section("async function attributionClientProvider", "async function bootstrapWizardClient");
  assert.match(attribution, /clientProvider: attributionClientProvider/);
  assert.match(attribution, /hostDependencies: hostStateDependencies/);
  assert.doesNotMatch(attribution, /attributionPanel\.setClient\(/);
  assert.doesNotMatch(attribution, /new AttributionPanel\(\{\s+client,/);
  const attributionCommand = section(
    "vscode.commands.registerCommand(\"openphysics.openAttributionResolution\"",
    "vscode.commands.registerCommand(\"openphysics.openLiterature\"",
  );
  assert.match(attributionCommand, /openAttributionResolution/);
  assert.doesNotMatch(attributionCommand, /getClient\(\)/);
  const wizard = section("wizardPanel = new WizardPanel", "onInitialized:");
  assert.match(wizard, /hostDependencies: hostStateDependencies/);

  const publication = section("function publishHostState", "async function refreshAfterHostMutation");
  const committed = publication.indexOf("state?.publishHostState(event)");
  assert.ok(committed >= 0);
  for (const panel of ["settingsPanel", "wizardPanel", "attributionPanel"]) {
    assert.ok(
      committed < publication.indexOf(`${panel}?.publishHostState(host)`),
      `${panel} receives only the committed guarded snapshot`,
    );
  }
});

test("connection-loss paths publish one host disconnect boundary", () => {
  const refresh = section("async function doRefresh", "function publishHostState");
  assert.match(refresh, /shouldPublishHostDisconnect\(/);
  assert.equal(
    refresh.match(/hostStateCoordinator\?\.disconnect\(\)/g)?.length,
    1,
    "one guarded host disconnect call exists in a fast refresh",
  );

  const restart = section("async function doStartFreshDaemon", "async function getClient");
  const disconnectCalls = restart.match(/hostStateCoordinator\?\.disconnect\(\)/g) ?? [];
  assert.equal(disconnectCalls.length, 1, "restart owns exactly one host disconnect boundary");
  // That single call belongs to the terminal failure path. Restart must not
  // clear the incumbent up front: doing so is what left the UI unusable for the
  // whole spawn, and the acquisition-side generation change already publishes
  // the boundary for a successful restart.
  assert.ok(
    restart.indexOf("await manager.startDaemon()")
      < restart.indexOf("hostStateCoordinator?.disconnect()"),
    "the only disconnect follows the spawn attempt rather than preceding it",
  );
  assert.doesNotMatch(
    restart.slice(0, restart.indexOf("await manager.startDaemon()")),
    /daemonClient\.replaceClient\(undefined\)/,
    "the incumbent client stays installed while its replacement boots",
  );
  assert.match(
    restart,
    /classifyRestartFailure\(/,
    "the failure path decides retention through the tested helper",
  );
  // The heartbeat can clear the installed client while a spawn is in flight, so
  // retaining an incumbent has to reinstall it rather than assume it survived.
  assert.match(
    restart.slice(restart.indexOf("outcome.retainIncumbent")),
    /daemonClient\.replaceClient\(incumbent\)/,
    "the retain branch reinstalls the connection it reports as still connected",
  );
});

test("production slow-route calls exist only in the coordinator adapter", () => {
  const srcRoot = path.join(process.cwd(), "src");
  const calls: Array<{ file: string; route: string }> = [];
  const visit = (directory: string): void => {
    for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
      const absolute = path.join(directory, entry.name);
      if (entry.isDirectory()) {
        if (entry.name !== "test") {
          visit(absolute);
        }
        continue;
      }
      if (!entry.name.endsWith(".ts")) {
        continue;
      }
      const text = fs.readFileSync(absolute, "utf8");
      for (const match of text.matchAll(/\b[A-Za-z_$][\w$]*\.(readiness|capabilities)\s*\(/g)) {
        calls.push({
          file: path.relative(srcRoot, absolute).replaceAll(path.sep, "/"),
          route: match[1],
        });
      }
    }
  };
  visit(srcRoot);

  assert.deepEqual(calls, [
    { file: "extension.ts", route: "readiness" },
    { file: "extension.ts", route: "capabilities" },
  ]);
});
