// Install the vscode runtime double before loading the module under test.
import { resetVscodeMock } from "./vscodeMock";
import { registerPanelRevival, RevivablePanel } from "../panelRevival";

import { strict as assert } from "node:assert";
import { test } from "node:test";

type FakePanel = { disposed: boolean; dispose: () => void };

function fakePanel(): FakePanel {
  const panel: FakePanel = { disposed: false, dispose: () => { panel.disposed = true; } };
  return panel;
}

function harness(
  panels: RevivablePanel[],
  activated: Promise<void> = Promise.resolve(),
) {
  const registered = new Map<string, any>();
  const errors: Array<{ viewType: string; error: unknown }> = [];
  const disposables = registerPanelRevival(panels, {
    activated: () => activated,
    registerSerializer: (viewType, serializer) => {
      registered.set(viewType, serializer);
      return { dispose: () => registered.delete(viewType) };
    },
    reportError: (viewType, error) => errors.push({ viewType, error }),
  });
  return { registered, errors, disposables };
}

test("registers one serializer per view type", () => {
  resetVscodeMock();
  const { registered, disposables } = harness([
    { viewType: "a", revive: async () => true, reopen: async () => true },
    { viewType: "b", revive: async () => true, reopen: async () => true },
  ]);

  assert.deepEqual([...registered.keys()], ["a", "b"]);
  assert.equal(disposables.length, 2);
});

test("a revival waits for activation before asking for its panel", async () => {
  resetVscodeMock();
  let release = () => undefined as void;
  const activated = new Promise<void>((resolve) => { release = resolve; });
  const seen: string[] = [];
  const { registered } = harness(
    [{ viewType: "a", revive: async () => { seen.push("revived"); return true; }, reopen: async () => true }],
    activated,
  );

  const panel = fakePanel();
  const pending = registered.get("a").deserializeWebviewPanel(panel as any, undefined);
  await Promise.resolve();
  // The panels do not exist yet; asking now would find nothing and close a tab
  // the user can see.
  assert.deepEqual(seen, []);

  release();
  await pending;
  assert.deepEqual(seen, ["revived"]);
  assert.equal(panel.disposed, false);
});

test("an editor with nothing to revive into is closed, not left dangling", async () => {
  resetVscodeMock();
  const { registered, errors } = harness([{ viewType: "a", revive: async () => false, reopen: async () => false }]);

  const panel = fakePanel();
  await registered.get("a").deserializeWebviewPanel(panel as any, undefined);

  assert.equal(panel.disposed, true);
  assert.deepEqual(errors, []);
});

test("a revival that throws is reported and closes its editor", async () => {
  resetVscodeMock();
  const boom = new Error("no client");
  const { registered, errors } = harness([
    { viewType: "a", revive: async () => { throw boom; }, reopen: async () => true },
  ]);

  const panel = fakePanel();
  await registered.get("a").deserializeWebviewPanel(panel as any, undefined);

  assert.equal(panel.disposed, true);
  assert.deepEqual(errors, [{ viewType: "a", error: boom }]);
});

// ---- host-only restarts: the editors VS Code keeps but never hands back ----

import * as vscode from "vscode";
import { tabGroups, recorded } from "./vscodeMock";
import {
  isHostOnlyRestart,
  orphanedPanelTabs,
  sweepOrphanedPanels,
} from "../panelRevival";

function webviewTab(viewType: string, isActive = false, label = viewType) {
  return { input: new vscode.TabInputWebview(viewType), isActive, label };
}

function group(viewColumn: number, tabs: unknown[]) {
  return { viewColumn, tabs };
}

test("a restart is recognised by the window session it shares with the last activation", () => {
  assert.equal(isHostOnlyRestart(undefined, "s1"), false, "a first activation compares against nothing");
  assert.equal(isHostOnlyRestart("s1", "s1"), true, "the same window: only the host restarted");
  assert.equal(isHostOnlyRestart("s1", "s2"), false, "a new window session: a reload restored the editors");
});

test("orphan detection reads the panel view type from VS Code's prefixed tab input", () => {
  resetVscodeMock();
  const ours = new Set(["a", "b"]);
  const groups = [
    group(1, [
      webviewTab("mainThreadWebview-a"),
      webviewTab("mainThreadWebview-other"),
      { input: { uri: "file:///x" }, isActive: true, label: "x.md" },
    ]),
    group(2, [webviewTab("mainThreadWebview-b", true)]),
  ];

  const orphans = orphanedPanelTabs(groups as any, ours);

  assert.deepEqual(
    orphans.map((o) => [o.viewType, o.viewColumn, o.isActive]),
    [["a", 1, false], ["b", 2, true]],
  );
});

test("the sweep closes each orphan and reopens its panel in the column it occupied", async () => {
  resetVscodeMock();
  const reopened: Array<[string, number]> = [];
  const closed: string[] = [];
  tabGroups.all = [
    group(1, [webviewTab("mainThreadWebview-a", true, "A"), webviewTab("mainThreadWebview-b", false, "B")]),
    group(2, [webviewTab("mainThreadWebview-c", false, "C")]),
  ];
  const panels = ["a", "b", "c"].map((viewType) => ({
    viewType,
    revive: async () => true,
    reopen: async (viewColumn: number) => {
      reopened.push([viewType, viewColumn]);
      return true;
    },
  }));

  const result = await sweepOrphanedPanels(panels as any, {
    tabGroups: () => tabGroups.all as any,
    closeTab: async (tab: any) => {
      closed.push(tab.label);
      return true;
    },
    reportError: () => assert.fail("no error expected"),
  });

  assert.deepEqual(closed.sort(), ["A", "B", "C"]);
  // The orphan that was active in its group reopens last, so it ends up active.
  assert.deepEqual(reopened, [["b", 1], ["c", 2], ["a", 1]]);
  assert.deepEqual(result, ["b", "c", "a"]);
});

test("an orphan with nothing to reopen into is closed and stays closed", async () => {
  resetVscodeMock();
  tabGroups.all = [group(1, [webviewTab("mainThreadWebview-a", false, "A")])];

  const result = await sweepOrphanedPanels(
    [{ viewType: "a", revive: async () => false, reopen: async () => false }] as any,
    {
      tabGroups: () => tabGroups.all as any,
      closeTab: (tab) => vscode.window.tabGroups.close(tab),
      reportError: () => assert.fail("no error expected"),
    },
  );

  assert.equal(recorded.closedTabs.length, 1);
  assert.deepEqual(result, []);
});

test("a reopen that throws is reported and does not stop the sweep", async () => {
  resetVscodeMock();
  tabGroups.all = [group(1, [webviewTab("mainThreadWebview-a", false, "A"), webviewTab("mainThreadWebview-b", false, "B")])];
  const errors: string[] = [];

  const result = await sweepOrphanedPanels(
    [
      { viewType: "a", revive: async () => true, reopen: async () => { throw new Error("engine gone"); } },
      { viewType: "b", revive: async () => true, reopen: async () => true },
    ] as any,
    {
      tabGroups: () => tabGroups.all as any,
      closeTab: (tab) => vscode.window.tabGroups.close(tab),
      reportError: (viewType, error) => errors.push(`${viewType}: ${(error as Error).message}`),
    },
  );

  assert.deepEqual(errors, ["a: engine gone"]);
  assert.deepEqual(result, ["b"]);
  assert.equal(recorded.closedTabs.length, 2);
});

test("an editor a serializer is already reviving is left to it", async () => {
  resetVscodeMock();
  let release = () => undefined as void;
  const activated = new Promise<void>((resolve) => { release = resolve; });
  const { registered } = harness(
    [{ viewType: "a", revive: async () => true, reopen: async () => true }],
    activated,
  );
  const pending = registered.get("a").deserializeWebviewPanel(fakePanel() as any, undefined);
  await Promise.resolve();
  tabGroups.all = [group(1, [webviewTab("mainThreadWebview-a", false, "A")])];

  const result = await sweepOrphanedPanels(
    [{ viewType: "a", revive: async () => true, reopen: async () => true }] as any,
    {
      tabGroups: () => tabGroups.all as any,
      closeTab: (tab) => vscode.window.tabGroups.close(tab),
      reportError: () => assert.fail("no error expected"),
    },
  );

  assert.deepEqual(result, []);
  assert.equal(recorded.closedTabs.length, 0, "the serializer owns that editor");
  release();
  await pending;
});
