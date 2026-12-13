import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import test from "node:test";

// `src/extension.ts` is excluded from the test compile (tsconfig.test.json), so
// its wiring is pinned by reading the source rather than by running it.
const source = fs.readFileSync(path.join(process.cwd(), "src", "extension.ts"), "utf8");

function section(start: string, end: string): string {
  const from = source.indexOf(start);
  const to = source.indexOf(end, from + start.length);
  assert.notEqual(from, -1, `missing source marker: ${start}`);
  assert.notEqual(to, -1, `missing source marker: ${end}`);
  return source.slice(from, to);
}

test("the user-guide command is registered unconditionally, beside Refresh", () => {
  const registrations = section(
    'vscode.commands.registerCommand("openphysics.refresh"',
    "// The setup command is registered before the action-bearing notification",
  );
  assert.match(registrations, /registerCommand\("openphysics\.openUserGuide"/);
  assert.match(registrations, /openUserGuide\(context\.extensionPath, workspaceRoot\)/);
});

test("the guide handler tries the packaged copy before the workspace fallback", () => {
  const handler = section("async function openUserGuide", "\n}\n");
  const bundled = handler.indexOf('path.join(extensionPath, "docs", "README.md")');
  const fallback = handler.indexOf('path.join(workspaceRoot, "docs", "README.md")');
  assert.ok(bundled >= 0, "the handler resolves the packaged guide");
  assert.ok(fallback >= 0, "the handler resolves the workspace guide");
  assert.ok(bundled < fallback, "the packaged copy is tried first");
  assert.ok(
    handler.indexOf('authoringMode === "authoring"') > bundled,
    "the workspace fallback is gated on authoring mode, after the packaged copy",
  );
  assert.equal(
    handler.match(/markdown\.showPreview/g)?.length,
    2,
    "both routes open the guide in Markdown preview",
  );
  const previews = [...handler.matchAll(/markdown\.showPreview/g)].map((m) => m.index ?? -1);
  const existence = [...handler.matchAll(/fs\.existsSync\(/g)].map((m) => m.index ?? -1);
  assert.equal(existence.length, 2, "each route checks that its copy of the guide exists");
  assert.ok(existence[0] < previews[0] && previews[0] < existence[1] && existence[1] < previews[1],
    "each preview is gated by the existence check of its own copy");
  assert.match(handler, /showErrorMessage/, "neither route available is reported");
});
