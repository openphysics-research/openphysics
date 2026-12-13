import test from "node:test";
import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";

/**
 * The revival registry is a list, and a list is the kind of thing a new panel
 * gets left out of. Both halves have to name every view type: the manifest, or
 * VS Code never activates us to revive it, and `revivablePanels()`, or the
 * editor is closed instead of restored.
 */
const root = process.cwd();
const extensionSource = fs.readFileSync(path.join(root, "src", "extension.ts"), "utf8");
const manifest = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8"));

/** Every panel class that declares an editor view type, by class name. */
function declaredViewTypes(): Map<string, string> {
  const panels = path.join(root, "src", "panels");
  const found = new Map<string, string>();
  for (const entry of fs.readdirSync(panels)) {
    if (!entry.endsWith(".ts")) {
      continue;
    }
    const source = fs.readFileSync(path.join(panels, entry), "utf8");
    const view = /static readonly viewType = "([A-Za-z]+)";/.exec(source);
    if (!view) {
      continue;
    }
    const cls = /export class (\w+) extends OpenPhysicsWebviewPanel/.exec(source);
    assert.ok(cls, `${entry} declares a view type but no panel class`);
    found.set(cls[1], view[1]);
  }
  return found;
}

test("every panel view type is declared as an activation event", () => {
  const events: string[] = manifest.activationEvents;
  for (const view of declaredViewTypes().values()) {
    assert.ok(
      events.includes(`onWebviewPanel:${view}`),
      `package.json is missing onWebviewPanel:${view}`,
    );
  }
});

test("every panel view type is in the revival registry", () => {
  const registry = extensionSource.slice(
    extensionSource.indexOf("function revivablePanels()"),
    extensionSource.indexOf("async function reviveInto"),
  );
  assert.notEqual(registry.length, 0, "revivablePanels() not found in extension.ts");
  for (const [cls, view] of declaredViewTypes()) {
    assert.ok(
      registry.includes(`viewType: ${cls}.viewType,`),
      `revivablePanels() is missing ${cls} (${view})`,
    );
  }
});

/** The registry's `revivalSubject<T>(X.viewType)` reads, by class name. */
function subjectsRead(): string[] {
  const registry = extensionSource.slice(
    extensionSource.indexOf("function revivablePanels()"),
    extensionSource.indexOf("async function reviveInto"),
  );
  return [...registry.matchAll(/revivalSubject<[^>]*>\((\w+)\.viewType\)/g)].map((m) => m[1]);
}

/** The `rememberRevivalSubject(X.viewType, …)` writes, by class name. */
function subjectsRecorded(): string[] {
  return [
    ...extensionSource.matchAll(/rememberRevivalSubject\((\w+)\.viewType,/g),
  ].map((m) => m[1]);
}

test("a panel that revives on a subject has something recording one", () => {
  const read = subjectsRead();
  assert.ok(read.length, "the registry reads at least one subject");
  const recorded = new Set(subjectsRecorded());
  for (const cls of read) {
    assert.ok(
      recorded.has(cls),
      `${cls} revives on a subject nothing records, so it always reopens blank`,
    );
  }
});

test("a recorded subject has something reading it", () => {
  // A write with no reader is state kept for nobody: either the panel reopens
  // on it or it should not be persisted at all.
  const read = new Set(subjectsRead());
  for (const cls of subjectsRecorded()) {
    assert.ok(read.has(cls), `${cls} records a subject no revival reads`);
  }
});

test("no activation event names a view type no panel declares", () => {
  const declared = new Set(declaredViewTypes().values());
  for (const event of manifest.activationEvents as string[]) {
    if (!event.startsWith("onWebviewPanel:")) {
      continue;
    }
    const view = event.slice("onWebviewPanel:".length);
    assert.ok(declared.has(view), `activation event for unknown view type: ${view}`);
  }
});

test("activation sweeps the editors a host-only restart leaves behind", () => {
  // VS Code hands editors to the serializers only at a window reload. After a
  // restart of the extension host alone the registry's other half runs: close
  // the orphans and reopen them in place, gated on the window session.
  const activate = extensionSource.slice(
    extensionSource.indexOf("export async function activate("),
    extensionSource.indexOf("async function activateExtension("),
  );
  assert.match(activate, /signalActivationSettled\(\);\s*\}\s*await reopenPanelsLeftByPreviousHost\(context\);/);
  assert.match(activate, /isHostOnlyRestart\(previous, current\)/);
  assert.match(activate, /sweepOrphanedPanels\(revivablePanels\(\)/);
});

test("every registry entry derives both ways an editor comes back", () => {
  const registry = extensionSource.slice(
    extensionSource.indexOf("function revivablePanels()"),
    extensionSource.indexOf("async function reviveInto"),
  );
  const entries = registry.match(/panelEntry\(\{/g) ?? [];
  assert.equal(entries.length, declaredViewTypes().size);
  assert.doesNotMatch(registry, /revive:|reopen:/, "entries name a target and an open path, nothing else");
});
