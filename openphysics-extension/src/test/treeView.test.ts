// Importing the vscode double first installs the `require("vscode")` hook before
// treeView / backendSetup (which import vscode) load below.
import { resetVscodeMock, configStore, vscodeMock } from "./vscodeMock";
import { dismissBackendUpdate, OpenPhysicsTreeProvider, SETUP_INCOMPLETE_KEY } from "../treeView";
import { refreshBackendState } from "../backendSetup";
import { ExtensionState } from "../state";
import {
  makeContext,
  makeMemento,
  tmpDir,
  writeBundledPayload,
  writeInstalledBackend,
} from "./backendFixture";

import { strict as assert } from "node:assert";
import * as fs from "node:fs";
import * as path from "node:path";
import { test } from "node:test";
import type * as vscode from "vscode";

function labelsOf(rows: Array<{ label?: unknown }>): string[] {
  return rows.map((r) => String(r.label));
}

function commandsOf(rows: Array<{ command?: unknown }>): Array<string | undefined> {
  return rows.map((r) => (r as { command?: { command?: string } }).command?.command);
}

function connectedProject(): ExtensionState {
  const state = new ExtensionState();
  state.update({ connected: true, health: { initialized: true } as never });
  return state;
}

function provider(
  state: ExtensionState,
  workspaceState: vscode.Memento = makeMemento(),
  mode: "preview" | "authoring" = "preview"
) {
  return new OpenPhysicsTreeProvider(state, mode, workspaceState);
}

/**
 * Open a real folder for the duration of `run` (the welcome entries'
 * `workbenchState != empty`). The folder is a fresh temp dir so the panel's
 * `.openphysics/config.json` probe reads a state this test set, never the
 * ambient filesystem: `project: true` stages the marker an initialized
 * workspace carries, and the default stages a workspace that is not a project.
 */
function withOpenFolder(run: (root: string) => void, opts: { project?: boolean } = {}): void {
  const root = tmpDir();
  if (opts.project) {
    fs.mkdirSync(path.join(root, ".openphysics"), { recursive: true });
    fs.writeFileSync(path.join(root, ".openphysics", "config.json"), "{}");
  }
  vscodeMock.workspace.workspaceFolders = [{ uri: { fsPath: root } }];
  try {
    run(root);
  } finally {
    vscodeMock.workspace.workspaceFolders = undefined;
  }
}

/** A workspace whose daemon answered: this is not an OpenPhysics project.
 *  `health` present with `initialized: false` is the confirmed answer, as
 *  distinct from `neverFetched()` below. */
function uninitializedProject(): ExtensionState {
  const state = new ExtensionState();
  state.update({ connected: true, health: { initialized: false } as never });
  return state;
}

/** A workspace whose daemon has not answered at all yet: no health, no error.
 *  Whether this is a starting project or a plain folder is decided by the
 *  on-disk config, which is why every caller stages it explicitly. */
function neverFetched(): ExtensionState {
  return new ExtensionState();
}

test("tree shows the install-prompt rows when the backend is fresh", () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  configStore.set("openphysics.backend", new Map([["home", tmpDir()]])); // empty home → fresh
  refreshBackendState(makeContext(root));

  const rows = provider(new ExtensionState()).getChildren();
  const labels = labelsOf(rows);
  assert.ok(labels.some((l) => l.includes("finish installing")), "finish-installing message row");
  assert.ok(labels.some((l) => l.includes("Install location")), "editable install-location row");
  assert.ok(
    rows.some((r) => (r as { command?: { command?: string } }).command?.command === "openphysics.setupBackend"),
    "the finish button routes to setupBackend"
  );
});

test("an available update takes over the whole panel", () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.8");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  assert.equal(refreshBackendState(makeContext(root)).status, "update");

  const rows = provider(connectedProject()).getChildren();
  const labels = labelsOf(rows);
  assert.equal(rows.length, 3, `takeover renders three rows, got ${labels.join(" | ")}`);
  assert.ok(labels[0].includes("9.9.10") && labels[0].includes("9.9.8"), "both versions are stated");
  assert.deepEqual(labels.slice(1), ["Update the backend", "Not now"]);
  assert.deepEqual(commandsOf(rows).slice(1), [
    "openphysics.setupBackend",
    "openphysics.dismissBackendUpdate",
  ]);
  assert.ok(!labels.includes("Observe"), "the project navigation is replaced, not decorated");
});

test("an installed backend newer than the extension takes over with a reinstall", () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.11");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  assert.equal(refreshBackendState(makeContext(root)).status, "downgrade");

  const labels = labelsOf(provider(connectedProject()).getChildren());
  assert.deepEqual(labels.slice(1), ["Reinstall the backend", "Not now"]);
});

test("'Not now' drops the takeover to the compact row, and the next version brings it back", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.8");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  refreshBackendState(makeContext(root));

  const workspaceState = makeMemento();
  await dismissBackendUpdate(workspaceState);

  const labels = labelsOf(provider(connectedProject(), workspaceState).getChildren());
  assert.deepEqual(
    labels,
    ["Update OpenPhysics", "Observe", "Configure", "Sharing", "User Guide"],
    "dismissed: one compact row above the project navigation"
  );

  // The dismissal is scoped to the version it was offered for.
  writeBundledPayload(root, "9.9.11");
  refreshBackendState(makeContext(root));
  const afterBump = labelsOf(provider(connectedProject(), workspaceState).getChildren());
  assert.deepEqual(afterBump.slice(1), ["Update the backend", "Not now"], "next version takes over again");
});

test("tree emits no version rows — the footer view owns them", () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  refreshBackendState(makeContext(root));

  const rows = provider(connectedProject()).getChildren();
  const labels = labelsOf(rows);
  assert.deepEqual(labels, ["Observe", "Configure", "Sharing", "User Guide"]);
  assert.ok(
    !rows.some((r) => (r as { description?: unknown }).description === "9.9.10"),
    "no row carries a version as its description"
  );
});

test("tree hides the Update row when the installed backend is current", () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10"); // same version → healthy
  configStore.set("openphysics.backend", new Map([["home", home]]));
  assert.equal(refreshBackendState(makeContext(root)).status, "healthy");

  const labels = labelsOf(provider(connectedProject()).getChildren());
  assert.ok(!labels.includes("Update OpenPhysics"), "no Update row when the backend is current");
});

test("Observe lists its panels in order and offers the Cluster Graph only after a cartography opt-in", () => {
  resetVscodeMock();
  healthyBackend();
  const state = connectedProject();
  const tree = provider(state);
  const observe = () => tree.getChildren().find(row => row.label === "Observe")!.children;
  assert.deepEqual(labelsOf(observe()), ["Dashboard", "Graph Viewer", "Communications", "Literature", "Activity Log"]);
  state.update({ settings: { capabilities: { cartography: { enabled: true } } } });
  assert.deepEqual(labelsOf(observe()), [
    "Dashboard", "Graph Viewer", "Cluster Graph", "Communications", "Literature", "Activity Log",
  ]);
  assert.deepEqual(commandsOf(observe()), [
    "openphysics.openDashboard", "openphysics.openGraphViewer", "openphysics.openClusterGraph",
    "openphysics.openCommsBrowser", "openphysics.openLiterature", "openphysics.openAuditView",
  ]);
});

test("Configure lists its panels in order and Sharing and User Guide are top-level commands", () => {
  resetVscodeMock();
  healthyBackend();
  const [, configure, sharing, guide] = provider(connectedProject()).getChildren();
  assert.deepEqual(labelsOf(configure.children), ["Project", "Project Guidance", "Settings"]);
  assert.deepEqual(commandsOf(configure.children), [
    "openphysics.openProject", "openphysics.editProjectGuidance", "openphysics.openSettings",
  ]);
  assert.deepEqual(commandsOf([sharing, guide]), ["openphysics.openSharing", "openphysics.openUserGuide"]);
  assert.deepEqual(labelsOf(sharing.children), []);
  assert.deepEqual(labelsOf(guide.children), []);
  assert.equal(configure.children[0].tooltip, "The research question and conventions of this project.");
});

test("an uninitialized project keeps a setup route beside the dismissed update row", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.8");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  refreshBackendState(makeContext(root));

  const workspaceState = makeMemento();
  withOpenFolder(() => {
    // The takeover owns the panel: updating is the action, setup can wait.
    const takeover = labelsOf(provider(uninitializedProject(), workspaceState).getChildren());
    assert.ok(!takeover.includes("Set Up OpenPhysics"), "no setup row competes with the takeover");
  });

  await dismissBackendUpdate(workspaceState);

  withOpenFolder(() => {
    const rows = provider(uninitializedProject(), workspaceState).getChildren();
    assert.deepEqual(labelsOf(rows), ["Update OpenPhysics", "Set Up OpenPhysics"]);
    assert.deepEqual(commandsOf(rows), [
      "openphysics.setupBackend",
      // The compact row makes the tree non-empty, so `viewsWelcome` cannot
      // render: this row is the only remaining route to project setup.
      "openphysics.initializeProject",
    ]);
  });
});

test("an interrupted setup is offered the resume row, not a fresh one", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.8");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  refreshBackendState(makeContext(root));

  const workspaceState = makeMemento();
  await dismissBackendUpdate(workspaceState);
  await workspaceState.update(SETUP_INCOMPLETE_KEY, true);

  withOpenFolder(() => {
    const rows = provider(uninitializedProject(), workspaceState).getChildren();
    assert.deepEqual(labelsOf(rows), ["Update OpenPhysics", "Finish Setting Up"]);
    assert.equal(commandsOf(rows)[1], "openphysics.finishSetup");
  });
});

test("with no folder open the setup row stays off: there is nothing to set up in", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.8");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  refreshBackendState(makeContext(root));

  const workspaceState = makeMemento();
  await dismissBackendUpdate(workspaceState);
  // vscodeMock.workspace.workspaceFolders is undefined → workbenchState == empty
  const labels = labelsOf(provider(uninitializedProject(), workspaceState).getChildren());
  assert.deepEqual(labels, ["Update OpenPhysics"]);
});

// ---- starting vs. not-a-project -----------------------------------------------
//
// Both states carry `health.initialized !== true`; only the on-disk config and
// the absence of a fetched answer tell them apart.

/** A healthy installed backend, so nothing above the project-state gate fires. */
function healthyBackend(): void {
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.10");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  refreshBackendState(makeContext(root));
}

test("a project whose engine has not answered yet shows that it is starting", () => {
  resetVscodeMock();
  healthyBackend();

  withOpenFolder(
    () => {
      const rows = provider(neverFetched()).getChildren();
      assert.deepEqual(labelsOf(rows), ["OpenPhysics is starting…"]);
      assert.deepEqual(commandsOf(rows), [undefined], "a fact, not an action");
      assert.equal(
        (rows[0] as { tooltip?: unknown }).tooltip,
        "Connecting to the OpenPhysics engine for this workspace."
      );
      assert.match(
        String((rows[0] as { iconPath?: { id?: string } }).iconPath?.id),
        /spin/,
        "the row spins while the connection is pending"
      );
    },
    { project: true }
  );
});

test("the same never-fetched state in a plain folder still offers setup", () => {
  resetVscodeMock();
  healthyBackend();

  // No `.openphysics/config.json`: nothing is starting, so the tree stays empty
  // and `viewsWelcome` renders the setup route it owns.
  withOpenFolder(() => {
    assert.deepEqual(labelsOf(provider(neverFetched()).getChildren()), []);
  });
});

test("a confirmed-uninitialized answer never reads as starting", () => {
  resetVscodeMock();
  healthyBackend();

  // Even with the config on disk: the daemon answered `initialized: false`, so
  // there is nothing left to wait for.
  withOpenFolder(
    () => {
      assert.deepEqual(labelsOf(provider(uninitializedProject()).getChildren()), []);
    },
    { project: true }
  );
});

/** A workspace whose daemon never answered because it failed to start. */
function startupFailed(message = "connection refused"): ExtensionState {
  const state = new ExtensionState();
  state.markDisconnected(new Error(message));
  return state;
}

test("a daemon error is reported as an error, not dressed up as starting", () => {
  resetVscodeMock();
  healthyBackend();

  withOpenFolder(
    () => {
      const labels = labelsOf(provider(startupFailed()).getChildren());
      assert.ok(!labels.includes("OpenPhysics is starting…"));
    },
    { project: true }
  );
});

test("a project whose engine failed to start gets an error row wired to restart", () => {
  resetVscodeMock();
  healthyBackend();

  withOpenFolder(
    () => {
      const rows = provider(startupFailed("connection refused")).getChildren();
      assert.deepEqual(labelsOf(rows), ["OpenPhysics failed to start — click to restart"]);
      assert.deepEqual(commandsOf(rows), ["openphysics.restartDaemon"]);
      assert.equal(
        (rows[0] as { tooltip?: unknown }).tooltip,
        "connection refused",
        "the tooltip carries what the daemon actually reported"
      );
      // Non-empty tree: `viewsWelcome` cannot render, so the "isn't a project
      // yet" copy never lands over a configured project.
      assert.ok(rows.length > 0);
    },
    { project: true }
  );
});

test("the same failure in a plain folder keeps the setup path", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.8");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  refreshBackendState(makeContext(root));

  const workspaceState = makeMemento();
  await dismissBackendUpdate(workspaceState);

  // No `.openphysics/config.json`: the daemon spawns for any folder, so its
  // failure here says nothing about the workspace being a project.
  withOpenFolder(() => {
    const rows = provider(startupFailed(), workspaceState).getChildren();
    assert.deepEqual(labelsOf(rows), ["Update OpenPhysics", "Set Up OpenPhysics"]);
    assert.deepEqual(commandsOf(rows), [
      "openphysics.setupBackend",
      "openphysics.initializeProject",
    ]);
  });

  // And with nothing above the project gate, the tree stays empty for the
  // welcome to own.
  resetVscodeMock();
  healthyBackend();
  withOpenFolder(() => {
    assert.deepEqual(labelsOf(provider(startupFailed()).getChildren()), []);
  });
});

test("a confirmed-uninitialized answer with an error still gets the error row", () => {
  resetVscodeMock();
  healthyBackend();

  // The daemon answered `initialized: false` and a later call failed, which
  // leaves that answer standing beside the error. The engine is what stopped
  // working, so the row is the same one a never-answered failure gets.
  const answered = new ExtensionState();
  answered.update({ connected: true, health: { initialized: false } as never });
  answered.markDisconnected(new Error("connection refused"));
  withOpenFolder(
    () => {
      const rows = provider(answered).getChildren();
      assert.deepEqual(labelsOf(rows), ["OpenPhysics failed to start — click to restart"]);
      assert.deepEqual(commandsOf(rows), ["openphysics.restartDaemon"]);
      assert.equal(
        (rows[0] as { tooltip?: unknown }).tooltip,
        "connection refused",
        "the tooltip carries what the daemon actually reported"
      );
      // Non-empty tree: `viewsWelcome` cannot render, so the "isn't a project
      // yet" copy never lands over a configured project whose engine failed.
      assert.ok(rows.length > 0);
    },
    { project: true }
  );
});

test("the errored row joins a dismissed update offer rather than hiding it", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.8");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  refreshBackendState(makeContext(root));

  const workspaceState = makeMemento();
  await dismissBackendUpdate(workspaceState);

  // The two rows answer different questions — one about the installation, one
  // about this workspace's engine — so the failure does not suppress an update
  // that may well be its cause.
  withOpenFolder(
    () => {
      const rows = provider(startupFailed(), workspaceState).getChildren();
      assert.deepEqual(labelsOf(rows), [
        "Update OpenPhysics",
        "OpenPhysics failed to start — click to restart",
      ]);
      assert.deepEqual(commandsOf(rows), [
        "openphysics.setupBackend",
        "openphysics.restartDaemon",
      ]);
    },
    { project: true }
  );
});

test("the starting row replaces the setup row rather than joining it", async () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.8");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  refreshBackendState(makeContext(root));

  const workspaceState = makeMemento();
  await dismissBackendUpdate(workspaceState);

  withOpenFolder(
    () => {
      const labels = labelsOf(provider(neverFetched(), workspaceState).getChildren());
      assert.deepEqual(labels, ["Update OpenPhysics", "OpenPhysics is starting…"]);
    },
    { project: true }
  );
});

test("an authoring workspace never reaches the starting row", () => {
  resetVscodeMock();
  healthyBackend();

  withOpenFolder(
    () => {
      const labels = labelsOf(
        provider(neverFetched(), makeMemento(), "authoring").getChildren()
      );
      assert.deepEqual(labels, ["Authoring"]);
    },
    { project: true }
  );
});

// ---- authoring mode -----------------------------------------------------------

test("an authoring workspace gets the compact update row, never the takeover", () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.8");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  assert.equal(refreshBackendState(makeContext(root)).status, "update");

  const rows = provider(connectedProject(), makeMemento(), "authoring").getChildren();
  assert.deepEqual(
    labelsOf(rows),
    ["Update OpenPhysics", "Authoring"],
    "the authoring tools stay reachable; version skew is routine in the install repo"
  );
  assert.equal(commandsOf(rows)[0], "openphysics.setupBackend");
});

test("an unfinished install still takes the authoring panel", () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  configStore.set("openphysics.backend", new Map([["home", tmpDir()]])); // empty home → fresh
  assert.equal(refreshBackendState(makeContext(root)).status, "fresh");

  const labels = labelsOf(provider(connectedProject(), makeMemento(), "authoring").getChildren());
  assert.ok(labels[0].includes("finish installing"), "no backend, no authoring tools");
  assert.ok(!labels.includes("Authoring"));
});

// ---- states with no installable backend ---------------------------------------

test("no bundled payload states the fact without blanking a live panel", () => {
  resetVscodeMock();
  configStore.set("openphysics.backend", new Map([["home", tmpDir()]]));
  // An extension root with no `bundled/` at all → no-payload. detect() answers
  // from the payload alone, so this says nothing about an INSTALLED backend —
  // a source checkout hits it with a fully working engine.
  assert.equal(refreshBackendState(makeContext(tmpDir())).status, "no-payload");

  const connected = provider(connectedProject()).getChildren();
  assert.match(String(connected[0].label), /missing its bundled backend payload/);
  assert.ok(connected.length > 1, "the live panel's navigation survives");

  const offline = new ExtensionState();
  const rows = provider(offline).getChildren();
  assert.equal(rows.length, 1, "no engine to serve anything: the fact takes the panel");
  assert.deepEqual(commandsOf(rows), [undefined], "nothing to click: the user cannot fix this");
});


test("authoring tools survive a source checkout without bundled payload", () => {
  resetVscodeMock();
  configStore.set("openphysics.backend", new Map([["home", tmpDir()]]));
  assert.equal(refreshBackendState(makeContext(tmpDir())).status, "no-payload");

  const labels = labelsOf(provider(connectedProject(), makeMemento(), "authoring").getChildren());
  assert.match(labels[0], /missing its bundled backend payload/);
  assert.ok(labels.includes("Authoring"), "the install repo's tools are the panel's point");
});

test("an unsupported platform states the fact instead of project rows", () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  writeInstalledBackend(home, "9.9.8"); // would be an update on a supported host
  configStore.set("openphysics.backend", new Map([["home", home]]));

  const realArch = process.arch;
  Object.defineProperty(process, "arch", { value: "ia32", configurable: true });
  try {
    assert.equal(refreshBackendState(makeContext(root)).status, "unsupported");
    const connected = provider(connectedProject()).getChildren();
    assert.match(String(connected[0].label), /not supported by the bundled backend/);
    assert.ok(connected.length > 1, "a live engine keeps its navigation");
    const rows = provider(new ExtensionState()).getChildren();
    assert.equal(rows.length, 1, "one message row and nothing else while offline");
    assert.deepEqual(commandsOf(rows), [undefined]);
  } finally {
    Object.defineProperty(process, "arch", { value: realArch, configurable: true });
  }
});

// ---- interrupted install ------------------------------------------------------

test("the install prompt takes precedence over the update takeover until the journal clears", () => {
  resetVscodeMock();
  const root = tmpDir();
  writeBundledPayload(root, "9.9.10");
  const home = tmpDir();
  // An interrupted provision: the journal still names the step it died in, and
  // the recorded version is older than the bundled one.
  writeInstalledBackend(home, "9.9.8", "install-wheel");
  configStore.set("openphysics.backend", new Map([["home", home]]));
  assert.equal(refreshBackendState(makeContext(root)).status, "incomplete");

  const workspaceState = makeMemento();
  const interrupted = labelsOf(provider(connectedProject(), workspaceState).getChildren());
  assert.ok(interrupted[0].includes("finish installing"), "the install prompt, not the takeover");
  assert.ok(!interrupted.includes("Not now"), "the update takeover does not preempt the install");

  // The install completes: the journal clears and records the new version.
  writeInstalledBackend(home, "9.9.10");
  assert.equal(refreshBackendState(makeContext(root)).status, "healthy");
  assert.deepEqual(
    labelsOf(provider(connectedProject(), workspaceState).getChildren()),
    ["Observe", "Configure", "Sharing", "User Guide"],
    "a finished install shows the project rows, never the install prompt again"
  );
});
