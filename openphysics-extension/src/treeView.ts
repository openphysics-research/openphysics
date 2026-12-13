import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";
import { cartographyEnabled, ExtensionState } from "./state";
import { AuthoringMode } from "./mode";
import { getBackendState } from "./backendSetup";
import type { DetectResult } from "./bootstrap/backend";

class OpenPhysicsTreeItem extends vscode.TreeItem {
  constructor(
    label: string,
    collapsibleState: vscode.TreeItemCollapsibleState,
    public readonly children: OpenPhysicsTreeItem[] = []
  ) {
    super(label, collapsibleState);
  }
}

export class OpenPhysicsTreeProvider implements vscode.TreeDataProvider<OpenPhysicsTreeItem> {
  private readonly onDidChangeTreeDataEmitter = new vscode.EventEmitter<OpenPhysicsTreeItem | undefined | void>();
  readonly onDidChangeTreeData = this.onDidChangeTreeDataEmitter.event;

  constructor(
    private readonly state: ExtensionState,
    private readonly authoringMode: AuthoringMode,
    private readonly workspaceState: vscode.Memento
  ) {}

  refresh(): void {
    this.onDidChangeTreeDataEmitter.fire();
  }

  getTreeItem(element: OpenPhysicsTreeItem): vscode.TreeItem {
    return element;
  }

  getChildren(element?: OpenPhysicsTreeItem): OpenPhysicsTreeItem[] {
    if (element) {
      return element.children;
    }
    return this.buildRoot();
  }

  // The sidebar is grouped navigation to the surviving webviews, plus an acute
  // daemon error when one is live. Readiness, provider status, and every
  // configurable control live in the Settings webview; anything that needs the
  // human routes to the dashboard attention inbox.
  private buildRoot(): OpenPhysicsTreeItem[] {
    const backend = getBackendState();
    // OpenPhysics isn't fully installed yet: the install prompt IS the panel —
    // nothing else can work until the one-time download finishes. This gate
    // runs first, so an interrupted install is never dressed up as an update.
    if (backend && (backend.status === "fresh" || backend.status === "incomplete")) {
      return installPromptRows(backend);
    }
    const snapshot = this.state.snapshot();
    // `no-payload`/`unsupported` say nothing about an INSTALLED backend —
    // detect() answers them from the bundled payload alone, before it reads
    // the journal — so they must not blank a panel whose engine works (a
    // source checkout has no bundled/ at all). The fact rides as a top row;
    // the panel is taken only when there is also no live engine to serve it.
    const blockedInstall =
      backend && (backend.status === "no-payload" || backend.status === "unsupported");
    // Authoring mode (the install repo, marked by `.openphysics-marker/`) is not a
    // research project: its front page is the skill-authoring tools alone. The
    // project navigation targets a research graph that does not exist here, so it
    // is omitted — but a daemon error still surfaces so a broken authoring daemon
    // is never silent. Version skew is routine in the install repo, so the update
    // offer rides along as the compact row and never takes the panel.
    if (this.authoringMode === "authoring") {
      const rows = [...compactUpdateRows(backend), ...translatedBuildRows(backend)];
      if (blockedInstall) {
        rows.unshift(blockedRow(backend!));
      }
      if (snapshot.lastError) {
        rows.push(this.errorItem(snapshot.lastError));
      }
      rows.push(this.authoringGroup());
      return rows;
    }
    if (blockedInstall && !snapshot.connected) {
      return [blockedRow(backend!)];
    }
    // In a research workspace a version mismatch takes the whole panel until the
    // user acts on it: the installed backend and this extension are a matched
    // pair, and a stale one is the single most likely cause of everything else
    // looking wrong. Updating is the intended next action, so nothing else —
    // including project setup — competes with it here.
    if (backend && isVersionMismatch(backend) && !this.updateDismissed(backend)) {
      return updateTakeoverRows(backend);
    }
    // Dismissed for this version: the offer drops to one compact row, kept
    // above every project-state gate so it shows even when no project is open.
    const rows = [...compactUpdateRows(backend), ...translatedBuildRows(backend)];
    if (blockedInstall) {
      rows.unshift(blockedRow(backend!));
    }
    // An uninitialized research workspace shows the `viewsWelcome`
    // ("Set Up OpenPhysics") — the daemon is an invisible background concern.
    // With no project and no update the rows are empty and the welcome takes
    // over. It renders only into an EMPTY tree, though, so once a row is here
    // the welcome is suppressed and this panel has to carry the setup route
    // itself or the workspace has no way to become a project.
    if (snapshot.health?.initialized !== true) {
      // Two very different situations reach here with `initialized !== true`.
      // `health` undefined means no answer has come back yet; combined with a
      // clean error slate and a `.openphysics/config.json` on disk, this
      // workspace IS a project whose engine has not reported in. Offering it
      // setup — or letting the empty tree fall through to the welcome, which
      // says the same thing — misreads a slow start as an unconfigured
      // workspace, so the starting row states the real state and takes the
      // place of both.
      if (snapshot.health === undefined && !snapshot.lastError && hasProjectConfig()) {
        rows.push(startingRow());
        return rows;
      }
      // A configured project whose engine is in error, whether or not it ever
      // answered: `markDisconnected` records the error without clearing a
      // `health` already in hand, so a workspace the daemon once answered
      // `initialized: false` for and then stopped answering arrives here with
      // both set. Either way the engine is what is wrong, not the workspace, so
      // the row is the error and the restart that fixes it — the setup path
      // below would offer to configure a project that is already configured,
      // and an empty tree would hand the same misreading to `viewsWelcome`. The
      // config probe carries the same weight it does above: the daemon is
      // spawned per folder whether or not one is a project, so an error on a
      // plain folder still belongs to the setup path below.
      if (snapshot.lastError && hasProjectConfig()) {
        rows.push(erroredRow(snapshot.lastError));
        return rows;
      }
      if (rows.length > 0 && hasWorkspaceFolder()) {
        rows.push(this.setupRow());
      }
      return rows;
    }
    if (snapshot.lastError) {
      rows.push(this.errorItem(snapshot.lastError));
    }
    if (snapshot.connected) {
      rows.push(...this.navigationGroups());
    }
    return rows;
  }

  private updateDismissed(backend: DetectResult): boolean {
    return this.workspaceState.get<string>(UPDATE_DISMISSED_KEY) === backend.bundledVersion;
  }

  // Reused copy: label, command, and tooltip are the package.json `viewsWelcome`
  // entries this row stands in for, so the panel offers the same two doors the
  // welcome would have — resuming an interrupted setup where one is pending.
  private setupRow(): OpenPhysicsTreeItem {
    return this.workspaceState.get<boolean>(SETUP_INCOMPLETE_KEY) === true
      ? commandItem(
          "Finish Setting Up",
          "openphysics.finishSetup",
          "rocket",
          "Project setup was interrupted before it finished."
        )
      : commandItem(
          "Set Up OpenPhysics",
          "openphysics.initializeProject",
          "rocket",
          "This workspace isn't an OpenPhysics project yet."
        );
  }

  private errorItem(message: string): OpenPhysicsTreeItem {
    const item = new OpenPhysicsTreeItem(`Error: ${message}`, vscode.TreeItemCollapsibleState.None);
    item.iconPath = new vscode.ThemeIcon("error");
    item.tooltip = message;
    return item;
  }

  // Research-project navigation lists Observe, Configure, Sharing, and the User Guide in order.
  private navigationGroups(): OpenPhysicsTreeItem[] {
    return [
      navGroup("Observe", "eye", [
        commandItem("Dashboard", "openphysics.openDashboard", "dashboard", "Your main overview and control window."),
        commandItem("Graph Viewer", "openphysics.openGraphViewer", "type-hierarchy", "Explore the dependency graph of your calculations."),
        ...(cartographyEnabled(this.state.snapshot())
          ? [commandItem("Cluster Graph", "openphysics.openClusterGraph", "circuit-board", "A high-level map of your research graph.")]
          : []),
        commandItem("Communications", "openphysics.openCommsBrowser", "mail", "Browse agent briefs, reports, relays, and review judgments."),
        commandItem("Literature", "openphysics.openLiterature", "book", "Browse registered papers, set build-upon stances, and import documents or chats."),
        commandItem("Activity Log", "openphysics.openAuditView", "history", "Full activity log: what's been happening in your project."),
      ]),
      navGroup("Configure", "settings-gear", [
        commandItem("Project", "openphysics.openProject", "project", "The research question and conventions of this project."),
        commandItem("Project Guidance", "openphysics.editProjectGuidance", "edit", "Edit standing project guidance for OpenPhysics agents."),
        commandItem("Settings", "openphysics.openSettings", "settings-gear", "Settings and configuration."),
      ]),
      commandItem("Sharing", "openphysics.openSharing", "share", "Manage shared origins and checkpoints."),
      commandItem("User Guide", "openphysics.openUserGuide", "question",
                  "Open the OpenPhysics user guide in Markdown preview."),
    ];
  }

  // The authoring-mode front page (install repo): the skill-authoring tools only.
  private authoringGroup(): OpenPhysicsTreeItem {
    return navGroup("Authoring", "tools", [
      commandItem("Skill Workshop", "openphysics.showSkillDiagnostics", "tools", "Author and inspect skill source: composition health and artifact previews."),
      commandItem("Substitution Inspector", "openphysics.openSubstitutionInspector", "symbol-parameter", "Inspect skill substitution sources and expansions."),
      commandItem("Predicate Playground", "openphysics.openPredicatePlayground", "beaker", "Evaluate skill fragment predicates against a synthetic config."),
      commandItem("Open Skill Source", "openphysics.openSkillSource", "file-code", "Open the authored skill source behind the current generated bundles."),
    ]);
  }
}

function navGroup(label: string, icon: string, children: OpenPhysicsTreeItem[]): OpenPhysicsTreeItem {
  const item = new OpenPhysicsTreeItem(label, vscode.TreeItemCollapsibleState.Expanded, children);
  item.iconPath = new vscode.ThemeIcon(icon);
  return item;
}

// A row that states a fact and offers nothing: the panel's own voice.
function messageItem(label: string, icon: string, tooltip: string): OpenPhysicsTreeItem {
  const item = new OpenPhysicsTreeItem(label, vscode.TreeItemCollapsibleState.None);
  item.iconPath = new vscode.ThemeIcon(icon);
  item.tooltip = tooltip;
  return item;
}

function commandItem(label: string, command: string, icon: string, tooltip: string): OpenPhysicsTreeItem {
  const item = new OpenPhysicsTreeItem(label, vscode.TreeItemCollapsibleState.None);
  item.iconPath = new vscode.ThemeIcon(icon);
  item.tooltip = tooltip;
  item.command = {
    command,
    title: label
  };
  return item;
}

// The three-line install prompt shown while OpenPhysics is still downloading its
// runtime (fresh/incomplete): a message, the (editable) install location, and
// the finish button. The location row carries an inline "edit" action via its
// `contextValue` (package.json `view/item/context`).
function installPromptRows(backend: DetectResult): OpenPhysicsTreeItem[] {
  const message = messageItem(
    "OpenPhysics needs to finish installing before it can work.",
    "cloud-download",
    "A one-time ~80 MB download sets everything up in one folder."
  );

  const location = new OpenPhysicsTreeItem(
    `Install location: ${backend.home}`,
    vscode.TreeItemCollapsibleState.None
  );
  location.iconPath = new vscode.ThemeIcon("folder");
  location.tooltip = backend.home;
  location.contextValue = "openphysics.installLocation";

  const finish = commandItem(
    "Finish installing",
    "openphysics.setupBackend",
    "check",
    "Download and set up OpenPhysics (~80 MB, one time)."
  );

  return [message, location, finish];
}

/** Whether a folder is open at all (the `workbenchState != empty` the welcome
 *  entries gate on). */
function hasWorkspaceFolder(): boolean {
  return (vscode.workspace.workspaceFolders?.length ?? 0) > 0;
}

/** Whether the open workspace already holds an initialized project on disk.
 *  Read from the filesystem rather than from the daemon: this question has to
 *  be answerable precisely when the daemon has not answered anything yet. */
function hasProjectConfig(): boolean {
  const root = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
  if (!root) {
    return false;
  }
  return fs.existsSync(path.join(root, ".openphysics", "config.json"));
}

/** The engine has not reported in yet on a workspace that is a project. */
function startingRow(): OpenPhysicsTreeItem {
  return messageItem(
    "OpenPhysics is starting…",
    "loading~spin",
    "Connecting to the OpenPhysics engine for this workspace."
  );
}

/** The engine failed to start on a workspace that is a project. The recorded
 *  failure is the tooltip; the row itself is the way back. */
function erroredRow(message: string): OpenPhysicsTreeItem {
  return commandItem(
    "OpenPhysics failed to start — click to restart",
    "openphysics.restartDaemon",
    "error",
    message
  );
}

// The one-row form of the update offer: what the panel shows once the takeover
// has been dismissed, and the only form an authoring workspace ever sees.
function compactUpdateRows(backend: DetectResult | undefined): OpenPhysicsTreeItem[] {
  if (backend?.status === "update") {
    return [
      commandItem(
        "Update OpenPhysics",
        "openphysics.setupBackend",
        "cloud-download",
        "An OpenPhysics update is available. Review and install it."
      ),
    ];
  }
  if (backend?.status === "downgrade") {
    return [
      commandItem(
        "Reinstall OpenPhysics",
        "openphysics.setupBackend",
        "cloud-download",
        "The installed OpenPhysics is newer than this extension. Reinstall to match."
      ),
    ];
  }
  return [];
}

/**
 * The installed CPython is a foreign-architecture build running under the OS's
 * translation layer. Not a mismatch to take the panel over — everything works,
 * only slower — so it rides as its own two rows wherever the compact update
 * offer does, and the reinstall is the ordinary backend gesture with the
 * architecture named in the request.
 */
function translatedBuildRows(backend: DetectResult | undefined): OpenPhysicsTreeItem[] {
  if (!backend?.translated) {
    return [];
  }
  const warning =
    process.platform === "win32"
      ? "OpenPhysics's Python was installed as an x64 build, but this PC has an "
        + "ARM64 processor, so it runs through emulation and is slower than it "
        + "needs to be. Reinstall OpenPhysics to switch to the native build."
      : "OpenPhysics's Python was installed as an Intel (x86_64) build, but this "
        + "Mac has an Apple Silicon processor, so it runs through Rosetta "
        + "translation and is slower than it needs to be. Reinstall OpenPhysics "
        + "to switch to the native build.";
  return [
    messageItem(warning, "warning", warning),
    commandItem("Reinstall", "openphysics.setupBackend", "cloud-download", warning),
  ];
}

/** The installed backend and this extension are different versions. */
function isVersionMismatch(backend: DetectResult): boolean {
  return backend.status === "update" || backend.status === "downgrade";
}

/**
 * The version-mismatch takeover: while the installed backend does not match the
 * extension, this IS the panel. `Not now` (below) trades it for the compact row.
 */
function updateTakeoverRows(backend: DetectResult): OpenPhysicsTreeItem[] {
  const bundled = backend.bundledVersion ?? "unknown";
  const installed = backend.installedVersion ?? "unknown";
  const message = messageItem(
    `This extension bundles OpenPhysics ${bundled}. The installed backend is ${installed}.`,
    "cloud-download",
    backend.detail
  );
  const action = commandItem(
    backend.status === "downgrade" ? "Reinstall the backend" : "Update the backend",
    "openphysics.setupBackend",
    "cloud-download",
    `Install OpenPhysics ${bundled}, the version this extension was built against.`
  );
  const notNow = commandItem(
    "Not now",
    "openphysics.dismissBackendUpdate",
    "close",
    `Keep OpenPhysics ${installed} and hide this until the next version.`
  );
  return [message, action, notNow];
}

/** No backend can be installed here at all — state the reason and stop. */
function blockedRow(backend: DetectResult): OpenPhysicsTreeItem {
  const label =
    backend.status === "unsupported"
      ? "This platform is not supported by the bundled backend."
      : "This build of the extension is missing its bundled backend payload.";
  return messageItem(label, "error", backend.detail);
}

// The takeover is dismissed per target version, so the next release brings it
// back: the workspace records which bundled version was waved off.
const UPDATE_DISMISSED_KEY = "openphysics.backendUpdateDismissedVersion";

/** The wizard host's "Step 1 ran, Step 2 never committed" flag (written in
 *  extension.ts); the panel reads it to offer the same row the interrupted-setup
 *  welcome entry would have. */
export const SETUP_INCOMPLETE_KEY = "openphysics.setupInProgress";

/** Record the `Not now` click against the version currently being offered. */
export async function dismissBackendUpdate(workspaceState: vscode.Memento): Promise<void> {
  const offered = getBackendState()?.bundledVersion;
  if (!offered) {
    return;
  }
  await workspaceState.update(UPDATE_DISMISSED_KEY, offered);
}
