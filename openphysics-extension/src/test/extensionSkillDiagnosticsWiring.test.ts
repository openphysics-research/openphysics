import test from "node:test";
import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";

const extensionSource = fs.readFileSync(
  path.join(process.cwd(), "src", "extension.ts"),
  "utf8",
);

function section(start: string, end: string): string {
  const startIndex = extensionSource.indexOf(start);
  const endIndex = extensionSource.indexOf(end, startIndex + start.length);
  assert.notEqual(startIndex, -1, `missing source marker: ${start}`);
  assert.notEqual(endIndex, -1, `missing source marker: ${end}`);
  return extensionSource.slice(startIndex, endIndex);
}

test("extension routes skill diagnostics through the nonblocking coordinator", () => {
  const setup = section(
    "skillDiagnosticsCoordinator = createSkillDiagnosticsCoordinator",
    "const skillSourceWatcher",
  );
  assert.equal(
    extensionSource.match(/\.skillDiagnostics\(/g)?.length,
    2,
    "only the coordinator loader's initial request and one 409 retry may call the endpoint",
  );
  assert.equal(setup.match(/\.skillDiagnostics\(/g)?.length, 2);
  assert.doesNotMatch(setup, /scopedClientProvider|getClient\(/);
  assert.match(setup, /connectionGeneration/);
  assert.match(setup, /isProjectNotInitializedError/);
  assert.match(
    setup,
    /catch \(initError\)[\s\S]*OpenPhysics authoring fixture initialization failed:[\s\S]*throw error;[\s\S]*return client\.skillDiagnostics\(scope\)/,
    "failed fixture initialization must log and preserve the original diagnostics 409",
  );

  const sourceChange = section(
    "const sourceChangeHandler = createSkillSourceChangeHandler",
    "const onSkillSourceChange",
  );
  assert.match(sourceChange, /invalidateDiagnostics: invalidateSkillDiagnosticsScopes/);
  assert.match(sourceChange, /refreshFast:/);
  assert.match(sourceChange, /scheduleDiagnostics: scheduleSkillDiagnosticsScopes/);

  const refresh = section("async function doRefresh", "function publishHostState");
  assert.ok(refresh.indexOf("refreshFast()") < refresh.indexOf("eventPolicy?.fastLifecycleCompleted()"));
  assert.doesNotMatch(refresh, /scheduleSkillDiagnosticsScopes\(\)/);
  assert.match(
    refresh,
    /if \(shouldPublishHostDisconnect\([\s\S]*?\)\) \{[\s\S]*?hostStateCoordinator\?\.disconnect\(\);\s*\}/,
    "host disconnect publication uses the deduplicating identity policy",
  );
  assert.match(
    refresh,
    /if \(!activeClient\) \{\s*skillDiagnosticsCoordinator\?\.disconnect\(\);\s*\}/,
    "a lost client independently disconnects diagnostics",
  );
  assert.doesNotMatch(
    refresh,
    /invalidateSkillDiagnosticsScopes\(\)/,
    "an ordinary lifecycle refresh must not make diagnostics dirty",
  );

  const problemPublication = section("function publishSkillProblems", "async function startDaemon");
  assert.match(problemPublication, /replaceDiagnosticCollection\(daemonSkillDiagnosticCollection, entries\)/);
  assert.doesNotMatch(problemPublication, /daemonSkillDiagnosticCollection\?\.set\(entries\)/);

  const deactivate = section("export function deactivate", "const degradedFollowUp");
  assert.ok(
    deactivate.indexOf("skillDiagnosticsCoordinator?.dispose()")
      < deactivate.indexOf("lifecycleRunner.cancel()"),
  );
  assert.ok(deactivate.indexOf("lifecycleRunner.cancel()") < deactivate.indexOf("daemonClient.terminate()"));
});
