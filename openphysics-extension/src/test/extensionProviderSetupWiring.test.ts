import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import test from "node:test";

// `extension.ts` is left out of the test build, so the command that runs a
// provider setup action by hand is read as text.
const source = fs.readFileSync(path.join(process.cwd(), "src", "extension.ts"), "utf8");

function section(start: string, end: string): string {
  const from = source.indexOf(start);
  const to = source.indexOf(end, from + start.length);
  assert.notEqual(from, -1, `missing source marker: ${start}`);
  assert.notEqual(to, -1, `missing source marker: ${end}`);
  return source.slice(from, to);
}

const command = (): string =>
  section("async function runProviderSetupAction", "function isStaleCodexMcpSetupResult");

test("a manual run shows the result it got, the retry's where one ran, and then reads the host state again", () => {
  const run = command();
  const tryAt = run.indexOf("  try {");
  assert.ok(run.indexOf("let retryResult: unknown;") !== -1, "the retry's answer is the function's");
  assert.ok(run.indexOf("let retryResult: unknown;") < tryAt, "declared before the try");
  assert.match(run, /retryResult = await retryClient\?\.runProviderSetupAction\(selected\);/);
  const answered = run.slice(tryAt, run.lastIndexOf("} catch (error) {"));
  const shown = answered.indexOf(
    "showSetupResult(setupResultToShow(result, retryResult), line => output?.appendLine(line));",
  );
  const refreshed = answered.indexOf("await refreshAfterHostMutation();");
  assert.notEqual(shown, -1, "the result is shown with the channel's append");
  assert.ok(refreshed !== -1 && shown < refreshed, "the result is shown first, then the host state read");
  assert.equal(answered.match(/await refreshAfterHostMutation\(\);/g)?.length, 1);
  assert.match(
    answered,
    /showSetupResult\(setupResultToShow\(result, retryResult\), line => output\?\.appendLine\(line\)\);\s*try \{\s*await refreshAfterHostMutation\(\);\s*\} catch \{\s*(?:\/\/[^\n]*\n\s*)*\}\s*$/,
    "a refresh that fails after an action that answered reaches no catch of the action's",
  );
  assert.equal(run.includes("OpenPhysics provider setup action completed."), false);
  assert.equal(source.includes('"OpenPhysics provider setup action completed."'), false);
});

test("a run that throws shows its failure and then reads the host state again, dropping a failed refresh", () => {
  const run = command();
  const handler = run.slice(run.lastIndexOf("} catch (error) {"));
  const failure = handler.indexOf(
    "vscode.window.showErrorMessage(notificationText(`Provider setup action failed: ${formatError(error)}`));",
  );
  const refresh = handler.indexOf("await refreshAfterHostMutation();");
  assert.notEqual(failure, -1, "the failure's message is shown, made safe for a notification");
  assert.notEqual(refresh, -1, "the host state is read again after a run that threw");
  assert.ok(failure < refresh, "the failure is shown first");
  assert.match(
    handler,
    /try \{\s*await refreshAfterHostMutation\(\);\s*\} catch \{\s*(?:\/\/[^\n]*\n\s*)*\}/,
    "in a try of its own whose catch rethrows nothing",
  );
  assert.equal(handler.match(/vscode\.window\.show\w+Message\(/g)?.length, 1, "the only notification");
});

test("Set Provider is handed the output channel's append", () => {
  assert.match(
    source,
    /vscode\.commands\.registerCommand\("openphysics\.setProvider", async \(\) => setProviderCommand\(\s*await getClient\(\),\s*\(\) => refreshAfterHostMutation\("all"\),\s*line => output\?\.appendLine\(line\),\s*\)\),/,
  );
});

test("an action picked from the palette's list is asked about before it runs, and one named by the caller is not", () => {
  const run = command();
  const picking = run.slice(run.indexOf("if (!selected) {"), run.indexOf("// The retry's answer"));
  const asked = picking.indexOf("if (!picked || !(await confirmSetupAction(picked.action))) {");
  const chosen = picking.indexOf("selected = picked.action.id;");
  assert.notEqual(asked, -1, "the pick is asked about through the shared question");
  assert.ok(chosen > asked, "the pick becomes the action to run only once it is confirmed");
  assert.equal(run.match(/confirmSetupAction\(/g)?.length, 1, "asked once, for a pick alone");
  assert.ok(
    run.indexOf("await activeClient.runProviderSetupAction(selected);") > run.indexOf("selected = picked.action.id;"),
    "the action runs after the question",
  );
});
