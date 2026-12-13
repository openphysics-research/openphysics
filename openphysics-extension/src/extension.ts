import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";
import { BackendClient } from "./backendClient";
import { LayoutRuntimeRegistration, type LayoutRuntimeConfig } from "./layoutRuntime";
import {
  chooseInstallLocationCommand,
  ENGINE_RESTARTED_MESSAGE,
  getBackendState,
  onBackendProvisioned,
  onBackendStateChanged,
  refreshBackendState,
  removeBackendCommand,
  resolveDaemonPythonPath,
  restartEngineAfterProvision,
  rollbackBackendCommand,
  restoreAuthoringBackupCommand,
  refreshInstalledArchitecture,
  showBackendUpdateToast,
  setupBackendCommand,
  type SetupBackendOptions,
} from "./backendSetup";
import {
  DaemonConfig,
  DaemonManager,
  WINDOW_CLOSED,
  readMachineScopedUrlOverride,
} from "./daemonManager";
import { AuthoringMode, detectAuthoringModeFromPath } from "./mode";
import { confirmSetupAction, notificationText, setupResultToShow, showSetupResult } from "./providerSetupResult";
import {
  onReleaseNotesSeen,
  RELEASE_NOTES_COMMAND,
  showReleaseNotes,
  unseenReleaseNotesVersion,
} from "./releaseNotes";
import { AuthoringCatalog } from "./skillSource/catalog";
import { registerSkillSourceCompletion } from "./skillSource/completion";
import { registerSkillSourceDefinition } from "./skillSource/definition";
import { registerSkillSourceDiagnostics } from "./skillSource/diagnosticsProvider";
import { registerSkillSourceHover } from "./skillSource/hover";
import { registerSkillSourceSemanticTokens } from "./skillSource/semanticTokens";
import { createSkillSourceChangeHandler } from "./skillSource/sourceChange";
import {
  activationRoute,
  classifyRestartFailure,
  currentHostStateClientSnapshot,
  DaemonClientLifecycle,
  DegradedRefreshFollowUp,
  ExtensionEventPolicyController,
  type HostStateMutationDependencies,
  LifecycleTaskRunner,
  publishProjectInitialized,
  refreshExtensionState,
  shouldPublishHostDisconnect,
  wizardClientRoute,
  ScopedClientProvider,
} from "./extensionCore";
import {
  createHostStateCoordinator,
  HostStateCoordinator,
  HostStateEvent,
} from "./hostStateCoordinator";
import { GraphPanel } from "./panels/graphPanel";
import { NodeInspectorPanel, forgetDeletedInspection } from "./panels/nodeInspectorPanel";
import { ProposalPanel } from "./panels/proposalPanel";
import { AuditPanel } from "./panels/auditPanel";
import { CommsBrowserPanel, CommsFilter } from "./panels/commsBrowserPanel";
import { ProjectGuidancePanel } from "./panels/projectGuidancePanel";
import { ProjectPanel } from "./panels/projectPanel";
import { SKILL_DIFF_SCHEME, SkillDiffContentProvider } from "./panels/skillDiffContentProvider";
import { SkillWorkshopPanel, WorkshopDiagnosticsScope } from "./panels/skillWorkshopPanel";
import { isProjectNotInitializedError } from "./panels/_workflowShared";
import { readinessFocus, SettingsFocus, SettingsPanel } from "./panels/settingsPanel";
import { DashboardPanel } from "./panels/dashboardPanel";
import { ClusterGraphPanel } from "./panels/clusterGraphPanel";
import {
  composeSkillsCommand,
  openSkillSource,
  openTmpConfigCommand,
  scaffoldCapabilityCommand,
  scaffoldRoleCommand,
  setLabelsLockedCommand,
  setProviderCommand,
  showSkillManifest,
  toggleAgentFlagClearingCommand,
  toggleAutoNodeEditsCommand,
  toggleFlagRepairModeCommand
} from "./panels/workflowCommands";
import { PredicatePlaygroundPanel } from "./panels/predicatePlaygroundPanel";
import { SubstitutionInspectorPanel } from "./panels/substitutionInspectorPanel";
import { LiteraturePanel } from "./panels/literaturePanel";
import { openLiteraturePdf } from "./literaturePdfOpener";
import { SharingPanel, type SharingInspectionSubject } from "./panels/sharingPanel";
import { SharingInspectionPanel } from "./panels/sharingInspectionPanel";
import type { SharingFocus } from "./sharingModel";
import { ReferencesViewPanel } from "./panels/referencesPanel";
import { AttributionPanel } from "./panels/attributionPanel";
import { WizardPanel } from "./panels/wizardPanel";
import { OpenPhysicsWebviewPanel } from "./panels/webviewPanelBase";
import {
  isHostOnlyRestart,
  registerPanelRevival,
  RevivablePanel,
  sweepOrphanedPanels,
} from "./panelRevival";
import {
  initRevivalSubjects,
  rememberRevivalSubject,
  revivalSubject,
} from "./panels/revivalSubject";
import { cartographyEnabled, ExtensionState, formatError } from "./state";
import { OpenPhysicsFooterViewProvider } from "./footerView";
import { dismissBackendUpdate, OpenPhysicsTreeProvider, SETUP_INCOMPLETE_KEY } from "./treeView";
import { TypedEventRegistry } from "./api/typedEvents";
import {
  createSkillDiagnosticsCoordinator,
  SkillDiagnosticsCoordinator,
  SkillDiagnosticsEvent,
} from "./skillDiagnosticsCoordinator";
import { mapSkillDiagnosticsToProblems } from "./skillProblems";
import { DaemonConnection, SkillDiagnostics } from "./types";
import { replaceDiagnosticCollection } from "./diagnosticCollectionReplace";

let manager: DaemonManager | undefined;
const daemonClient = new DaemonClientLifecycle<BackendClient>();
const layoutRuntimeRegistration = new LayoutRuntimeRegistration();
let state: ExtensionState | undefined;
let treeProvider: OpenPhysicsTreeProvider | undefined;
let footerProvider: OpenPhysicsFooterViewProvider | undefined;
let statusBar: vscode.StatusBarItem | undefined;
let output: vscode.OutputChannel | undefined;
let heartbeat: NodeJS.Timeout | undefined;
// One notification per daemon outage, and only when no panel is surfacing it.
let daemonDownNotified = false;
// Set by OpenPhysics: Stop Engine. The heartbeat respawns a daemon it finds
// gone; a user who deliberately stopped the engine gets it back only when they
// ask for it, through Start or Restart.
let engineStoppedByUser = false;
// Set while a Stop Engine is waiting for the engine to actually be gone. A third
// status-bar state beside connected and disconnected: the engine answers the
// shutdown request at once and only then waits for the work already writing into
// the project, so "disconnected" would be a lie for as long as that takes.
let engineStopping = false;
// Sticky once we have confirmed a real, *initialized research* project's daemon
// (health.initialized && not authoring — authoring health is marker-True). The
// daemon-down notification fires only after this, so an uninitialized project or
// the authoring install repo never nags about a daemon that is not expected to
// carry research work.
let sawInitializedResearchProject = false;
// Frames arrive every ~2s; 10s of silence is several missed ticks — past
// jitter, and under the webview's own 8s down-banner plus one heartbeat.
const SSE_STALE_MS = 10_000;
let eventRegistry: TypedEventRegistry | undefined;
let refreshTimer: NodeJS.Timeout | undefined;
let graphPanel: GraphPanel | undefined;
let nodeInspectorPanel: NodeInspectorPanel | undefined;
let proposalPanel: ProposalPanel | undefined;
let auditPanel: AuditPanel | undefined;
let commsBrowserPanel: CommsBrowserPanel | undefined;
let projectGuidancePanel: ProjectGuidancePanel | undefined;
let settingsPanel: SettingsPanel | undefined;
let projectPanel: ProjectPanel | undefined;
let skillWorkshopPanel: SkillWorkshopPanel | undefined;
let dashboardPanel: DashboardPanel | undefined;
let clusterGraphPanel: ClusterGraphPanel | undefined;
let sharingPanel: SharingPanel | undefined;
let predicatePlaygroundPanel: PredicatePlaygroundPanel | undefined;
let substitutionInspectorPanel: SubstitutionInspectorPanel | undefined;
let referencesViewPanel: ReferencesViewPanel | undefined;
let literaturePanel: LiteraturePanel | undefined;
let attributionPanel: AttributionPanel | undefined;
let wizardPanel: WizardPanel | undefined;
let daemonSkillDiagnosticCollection: vscode.DiagnosticCollection | undefined;
let editorSkillDiagnosticCollection: vscode.DiagnosticCollection | undefined;
let skillDiagnosticsCoordinator: SkillDiagnosticsCoordinator<SkillDiagnostics> | undefined;
let hostStateCoordinator: HostStateCoordinator | undefined;
let eventPolicy: ExtensionEventPolicyController | undefined;
let authoringSkillProjectRoot: string | undefined;
let workshopDiagnosticsRequest: {
  scope: string | undefined;
  key: string;
  view: WorkshopDiagnosticsScope | undefined;
} | undefined;
let workshopDiagnosticsPublication: {
  view: WorkshopDiagnosticsScope;
  value: SkillDiagnostics;
} | undefined;
let authoringMode: AuthoringMode = "preview";
let authoringCatalog: AuthoringCatalog | undefined;
let authoringStatusBar: vscode.StatusBarItem | undefined;
let pendingActivation: { context: vscode.ExtensionContext; workspaceRoot: string } | undefined;
let projectActivationCompleted = false;
let extensionContext: vscode.ExtensionContext | undefined;

let signalActivationSettled: () => void = () => undefined;
const activationSettled = new Promise<void>((resolve) => {
  signalActivationSettled = resolve;
});

/**
 * Activation, wrapped so the panel-revival deferred fires on every exit path.
 *
 * VS Code offers a revived editor the moment its serializer registers, which is
 * earlier than the panels it revives into exist — and on the paths that build no
 * panels at all (an unrelated workspace, a half-finished setup) it never
 * happens. Both need the signal, or a revival waits forever on a tab the user
 * can see.
 */
export async function activate(context: vscode.ExtensionContext): Promise<void> {
  try {
    await activateExtension(context);
  } finally {
    signalActivationSettled();
  }
  await reopenPanelsLeftByPreviousHost(context);
}

/** Workspace-state key: the window session the previous activation ran in. */
const HOST_SESSION_KEY = "openphysics.hostSessionId";

/**
 * After a host-only restart, close the OpenPhysics editors the previous host
 * left behind and reopen each in place. VS Code restores editors through the
 * serializers only at a window reload; a restart of the extension host alone
 * — an extension update, `Developer: Restart Extension Host` — keeps every
 * editor on screen with its bridge leading to the host that is gone. The two
 * cases are told apart by the window session id, which a reload renews.
 */
async function reopenPanelsLeftByPreviousHost(context: vscode.ExtensionContext): Promise<void> {
  const previous = context.workspaceState.get<string>(HOST_SESSION_KEY);
  const current = vscode.env.sessionId;
  await context.workspaceState.update(HOST_SESSION_KEY, current);
  if (!isHostOnlyRestart(previous, current)) {
    return;
  }
  try {
    const reopened = await sweepOrphanedPanels(revivablePanels(), {
      tabGroups: () => vscode.window.tabGroups.all,
      closeTab: (tab) => vscode.window.tabGroups.close(tab),
      reportError: (viewType, error) =>
        output?.appendLine(
          `OpenPhysics could not reopen ${viewType} after the extension host restarted: ${formatError(error)}`
        ),
    });
    if (reopened.length) {
      output?.appendLine(
        `OpenPhysics reopened the panels the previous extension host left behind: ${reopened.join(", ")}.`
      );
    }
  } catch (error) {
    output?.appendLine(`OpenPhysics panel sweep failed: ${formatError(error)}`);
  }
}

async function activateExtension(context: vscode.ExtensionContext): Promise<void> {
  extensionContext = context;
  output = vscode.window.createOutputChannel("OpenPhysics");
  state = new ExtensionState();
  const workspaceRoot = workspaceRootPath();
  authoringMode = detectAuthoringModeFromPath(workspaceRoot);
  hostStateCoordinator = createHostStateCoordinator<BackendClient>({
    current: () => currentHostStateClientSnapshot(
      daemonClient.client,
      state?.snapshot(),
      authoringMode === "authoring",
    ),
    loadReadiness: (client, options) => client.readiness(options),
    loadCapabilities: client => client.capabilities(),
    publish: publishHostState,
  });
  eventPolicy = new ExtensionEventPolicyController({
    scheduleAmbientRefresh,
    invalidateHostState: () => hostStateCoordinator?.invalidate(),
    scheduleHostState: () => hostStateCoordinator?.schedule(),
    invalidateAmbientDiagnostics: invalidateAmbientSkillDiagnostics,
    invalidateAllDiagnostics: invalidateSkillDiagnosticsScopes,
    scheduleAmbientDiagnostics: scheduleAmbientSkillDiagnostics,
    scheduleAllDiagnostics: scheduleSkillDiagnosticsScopes,
    prepareSettingsFast: async () => {
      await Promise.all([
        projectGuidancePanel?.refresh().catch(() => undefined),
        settingsPanel?.refresh().catch(() => undefined),
        projectPanel?.refresh().catch(() => undefined),
        attributionPanel?.refreshFast().catch(() => undefined),
        wizardPanel?.onProjectFieldsChanged(),
      ]);
    },
    prepareSkillLibraryFast: async () => {
      await Promise.all([
        authoringCatalog?.refresh(),
        skillWorkshopPanel?.refreshFast().catch(() => undefined),
        // The role catalogue an entry's audience is picked from.
        projectGuidancePanel?.reloadRoles().catch(() => undefined),
      ]);
    },
    reportError: (label, error) =>
      output?.appendLine(`${label}: ${formatError(error)}`),
  });
  void vscode.commands.executeCommand(
    "setContext",
    "openphysics.authoringMode",
    authoringMode === "authoring"
  );
  // Read-only backend check on every activation (setup is offered, never
  // auto-run). Publishes the welcome-view context keys.
  const initialBackendState = refreshBackendState(context);
  // Before the first early return: an editor VS Code kept across a host restart
  // is waiting on a serializer whether or not this workspace turns out to be a
  // project, and nothing else ever closes it.
  initRevivalSubjects(context.workspaceState);
  context.subscriptions.push(
    ...registerPanelRevival(revivablePanels(), {
      activated: () => activationSettled,
      registerSerializer: (viewType, serializer) =>
        vscode.window.registerWebviewPanelSerializer(viewType, serializer),
      reportError: (viewType, error) =>
        output?.appendLine(
          `OpenPhysics panel revival failed for ${viewType}: ${formatError(error)}`
        ),
    })
  );
  statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 100);
  statusBar.command = "openphysics.refresh";
  statusBar.show();

  treeProvider = new OpenPhysicsTreeProvider(state, authoringMode, context.workspaceState);
  footerProvider = new OpenPhysicsFooterViewProvider(
    String(context.extension.packageJSON.version ?? "unknown"),
    () => unseenReleaseNotesVersion(context, getBackendState())
  );
  // Backend state (e.g. an available update) changes the side panel and the
  // dashboard toolbar; refresh both when it moves. The footer carries the
  // installed backend version, so an install or upgrade lands there too.
  onBackendStateChanged(() => {
    treeProvider?.refresh();
    footerProvider?.refresh();
    dashboardPanel?.notifyBackendStateChanged();
  });
  // Reading or dismissing the release notes retires the footer's "What's new"
  // label and the dashboard's inbox row together.
  onReleaseNotesSeen(() => {
    footerProvider?.refresh();
    dashboardPanel?.notifyBackendStateChanged();
  });
  // An engine running through any install is still executing what the install
  // just replaced; restart it onto what is now installed, with the line the
  // restart is handed. Either way the manager's construction-time config
  // predates the install — its resolved interpreter path may have been empty —
  // so it re-reads first, or the first post-install spawn fails until a window
  // reload. A window attached through the developer's URL override holds no
  // engine of its own: a restart there would spawn a second engine that takes
  // the project from the one the developer runs.
  onBackendProvisioned(outcome => {
    const daemonConfig = readDaemonConfig();
    manager?.setConfig(daemonConfig);
    const developerInterpreter = Boolean(
      vscode.workspace.getConfiguration("openphysics.daemon").get<string>("pythonPath")?.trim()
    );
    void restartEngineAfterProvision(
      outcome,
      daemonClient.client !== undefined && !daemonConfig.urlOverride,
      message => startFreshDaemon(message),
      developerInterpreter,
    );
  });
  context.subscriptions.push(
    output,
    statusBar,
    vscode.window.registerTreeDataProvider("openphysics.statusView", treeProvider),
    vscode.window.registerWebviewViewProvider(OpenPhysicsFooterViewProvider.viewType, footerProvider),
    vscode.commands.registerCommand("openphysics.refresh", refresh),
    vscode.commands.registerCommand("openphysics.retryNativeLayout", retryNativeLayoutBackend),
    vscode.commands.registerCommand("openphysics.setupBackend", async (options?: SetupBackendOptions) =>
      setupBackendCommand(context, output as vscode.OutputChannel, options ?? {})),
    vscode.commands.registerCommand("openphysics.chooseInstallLocation", async () => chooseInstallLocationCommand(context)),
    vscode.commands.registerCommand("openphysics.dismissBackendUpdate", async () => {
      await dismissBackendUpdate(context.workspaceState);
      treeProvider?.refresh();
    }),
    vscode.commands.registerCommand("openphysics.rollbackBackend", async () => rollbackBackendCommand(context, output as vscode.OutputChannel)),
    vscode.commands.registerCommand("openphysics.restoreAuthoringBackup", async () => restoreAuthoringBackupCommand(context, output as vscode.OutputChannel)),
    vscode.commands.registerCommand("openphysics.removeBackend", async () => removeBackendCommand(context, output as vscode.OutputChannel)),
    vscode.workspace.onDidChangeConfiguration((event) => {
      if (
        event.affectsConfiguration("openphysics.backend.home")
        || event.affectsConfiguration("openphysics.daemon.pythonPath")
      ) {
        refreshBackendState(context);
      }
      if (event.affectsConfiguration("openphysics.layout.wasmIdleTimeoutMinutes")) {
        void registerLayoutRuntime();
      }
    }),
    vscode.commands.registerCommand("openphysics.startDaemon", startDaemon),
    vscode.commands.registerCommand("openphysics.restartDaemon", restartDaemon),
    vscode.commands.registerCommand("openphysics.stopDaemon", stopDaemon),
    vscode.commands.registerCommand("openphysics.initializeProject", initializeProject),
    vscode.commands.registerCommand("openphysics.finishSetup", finishSetup),
    vscode.commands.registerCommand("openphysics.showProviderStatus", showProviderStatus),
    vscode.commands.registerCommand("openphysics.runProviderSetupAction", runProviderSetupAction),
    vscode.commands.registerCommand("openphysics.showOutput", () => output?.show()),
    vscode.commands.registerCommand("openphysics.openGraphViewer", openGraphViewer),
    vscode.commands.registerCommand("openphysics.openNodeInspector", openNodeInspector),
    vscode.commands.registerCommand("openphysics.openProposalReview", openProposalReview),
    vscode.commands.registerCommand("openphysics.openAuditView", openAuditView),
    vscode.commands.registerCommand(RELEASE_NOTES_COMMAND, async () =>
      showReleaseNotes(context, getBackendState())),
    vscode.commands.registerCommand("openphysics.composeSkills", async () => composeSkillsCommand(
      await getClient(),
      () => refreshAfterHostMutation("all"),
    )),
    vscode.commands.registerCommand("openphysics.setProvider", async () => setProviderCommand(
      await getClient(),
      () => refreshAfterHostMutation("all"),
      line => output?.appendLine(line),
    )),
    vscode.commands.registerCommand("openphysics.editProjectGuidance", openProjectGuidance),
    vscode.commands.registerCommand("openphysics.openSettings", openSettings),
    vscode.commands.registerCommand("openphysics.openProject", (path?: unknown) =>
      projectPanel?.open(typeof path === "string" ? path : undefined)),
    vscode.commands.registerCommand("openphysics.toggleFlagRepairMode", async () => toggleFlagRepairModeCommand(await getClient(), state?.snapshot().settings, refreshAfterHostMutation)),
    vscode.commands.registerCommand("openphysics.toggleAutoNodeEdits", async () => toggleAutoNodeEditsCommand(await getClient(), state?.snapshot().settings, refreshAfterHostMutation)),
    vscode.commands.registerCommand("openphysics.toggleAgentFlagClearing", async () => toggleAgentFlagClearingCommand(await getClient(), state?.snapshot().settings, refreshAfterHostMutation)),
    vscode.commands.registerCommand("openphysics.lockLabels", async () => setLabelsLockedCommand(await getClient(), true, refreshAfterHostMutation)),
    vscode.commands.registerCommand("openphysics.unlockLabels", async () => setLabelsLockedCommand(await getClient(), false, refreshAfterHostMutation)),
    vscode.commands.registerCommand("openphysics.openSkillSource", async () => openSkillSource(await getClient())),
    vscode.commands.registerCommand("openphysics.showSkillDiagnostics", openSkillWorkshop),
    vscode.commands.registerCommand("openphysics.showSkillManifest", async () => showSkillManifest(await getClient())),
    vscode.commands.registerCommand("openphysics.scaffoldRole", async () => scaffoldRoleCommand(
      await getClient(),
      () => refreshAfterHostMutation("all"),
    )),
    vscode.commands.registerCommand("openphysics.scaffoldCapability", async () => scaffoldCapabilityCommand(
      await getClient(),
      () => refreshAfterHostMutation("all"),
    )),
    vscode.commands.registerCommand("openphysics.openTmpConfig", async () => openTmpConfigCommand(workspaceRoot)),
    vscode.commands.registerCommand("openphysics.openPredicatePlayground", async () => openPredicatePlayground(workspaceRoot)),
    vscode.commands.registerCommand("openphysics.openSubstitutionInspector", async () => openSubstitutionInspector(workspaceRoot)),
    vscode.commands.registerCommand("openphysics.openReferencesView", async () => openReferencesView(workspaceRoot)),
    vscode.commands.registerCommand("openphysics.openAttributionResolution", openAttributionResolution),
    vscode.commands.registerCommand("openphysics.openLiterature", async () => openLiterature(workspaceRoot)),
    vscode.commands.registerCommand("openphysics.openDashboard", openDashboard),
    vscode.commands.registerCommand("openphysics.openCommsBrowser", openCommsBrowser),
    vscode.commands.registerCommand("openphysics.openClusterGraph", openClusterGraph),
    vscode.commands.registerCommand("openphysics.openSharing", openSharing),
    vscode.commands.registerCommand("openphysics.openUserGuide", async () =>
      openUserGuide(context.extensionPath, workspaceRoot))
  );

  // The setup command is registered before the action-bearing notification is
  // opened. The side panel remains the persistent update surface.
  void showBackendUpdateToast(context, initialBackendState);
  // One selfcheck for an install journalled before the architecture readings
  // existed; it republishes the state when it learns something.
  void refreshInstalledArchitecture(context);

  if (!workspaceRoot) {
    updateStatus("OpenPhysics: no workspace");
    return;
  }

  // Gate the heavy activation work (daemon spawn, file watcher, panels,
  // heartbeat) on the workspace being a OpenPhysics project or authoring
  // fixture. In an unrelated workspace, registering a recursive
  // file-system watcher and a 30s daemon heartbeat just costs CPU and
  // crowds out other extensions; the user can still run
  // `openphysics.initializeProject` to bootstrap a project on demand.
  const route = activationRoute({
    authoring: authoringMode === "authoring",
    project: isOpenPhysicsProject(workspaceRoot),
    setupInProgress: isSetupIncomplete(),
  });
  if (route === "defer") {
    updateStatus("OpenPhysics: not a OpenPhysics project");
    pendingActivation = { context, workspaceRoot };
    return;
  }
  if (route === "resume") {
    // Step 1 created `.openphysics/` but Step 2 never committed (a reload
    // mid-wizard): the project comes fully online as it was the moment Step 1
    // landed — its engine is recorded on disk and adopted from there — and the
    // flag keeps the side panel's "Finish Setting Up" door and the wizard's
    // Step-2 revival.
    void vscode.commands.executeCommand("setContext", "openphysics.setupIncomplete", true);
    updateStatus("OpenPhysics: finish project setup");
  }

  await completeProjectActivation(context, workspaceRoot);
}

async function completeProjectActivation(
  context: vscode.ExtensionContext,
  workspaceRoot: string
): Promise<void> {
  if (projectActivationCompleted) {
    return;
  }
  projectActivationCompleted = true;
  pendingActivation = undefined;

  // `initializeProject` may have already constructed a DaemonManager via
  // the lazy-bootstrap path; reuse it so we don't orphan its connection
  // state (preInitConnection) or spawn a duplicate daemon.
  if (!manager) {
    manager = new DaemonManager({
      workspaceRoot,
      config: readDaemonConfig(),
      frontendVersion: frontendVersion(),
      appendLine: line => output?.appendLine(line)
    });
  }
  const snapshotProvider = () => state!.snapshot();
  const registry = ensureEventRegistry();
  const openLiteratureReference = async (reference: string): Promise<void> => {
    const panel = await ensureLiteraturePanel(workspaceRoot);
    await panel?.openReference(reference);
  };
  graphPanel = new GraphPanel(context, getClient, snapshotProvider, openNodeInspector, openDashboardAtTarget, line => output?.appendLine(line), registry, openLiteratureReference);
  nodeInspectorPanel = new NodeInspectorPanel(
    context,
    getClient,
    labels => graphPanel?.highlight(labels),
    label => graphPanel?.hoverHighlight(label),
    line => output?.appendLine(line),
    async label => {
      if (!graphPanel) return;
      if (!graphPanel.isOpen) await graphPanel.open();
      graphPanel.revealReference(label);
    },
    openLiteratureReference,
    () => state?.snapshot(),
    // A node the user deleted is no subject to reopen on after a reload.
    forgetDeletedInspection,
  );
  proposalPanel = new ProposalPanel(context, getClient, line => output?.appendLine(line), openNodeInspector);
  auditPanel = new AuditPanel(context, getClient, openNodeInspector, line => output?.appendLine(line));
  commsBrowserPanel = new CommsBrowserPanel({
    context,
    clientProvider: getClient,
    appendLine: line => output?.appendLine(line),
    openNodeInspector,
    openDashboardAtTarget,
  });
  const skillDiffProvider = new SkillDiffContentProvider();
  context.subscriptions.push(
    vscode.workspace.registerTextDocumentContentProvider(SKILL_DIFF_SCHEME, skillDiffProvider)
  );
  const workflowDeps = {
    context,
    clientProvider: getClient,
    snapshotProvider,
    refresh,
    appendLine: (line: string) => output?.appendLine(line),
    getBackendUpdateAvailable: () => getBackendState()?.status === "update",
    getBackendVersionState: () => getBackendState(),
    skillDiffProvider
  };
  projectGuidancePanel = new ProjectGuidancePanel(workflowDeps);
  settingsPanel = new SettingsPanel(
    context,
    getClient,
    line => output?.appendLine(line),
    hostStateDependencies,
  );
  projectPanel = new ProjectPanel(context, getClient, line => output?.appendLine(line));
  skillWorkshopPanel = new SkillWorkshopPanel(workflowDeps);
  dashboardPanel = new DashboardPanel(workflowDeps, registry);
  clusterGraphPanel = new ClusterGraphPanel(workflowDeps, registry);
  sharingPanel = new SharingPanel(
    {
      context,
      clientProvider: getClient,
      appendLine: line => output?.appendLine(line),
      rememberOrigin: (originId) => rememberRevivalSubject(SharingPanel.viewType, originId ?? undefined),
      rememberInspection: (subject) => rememberRevivalSubject(SharingInspectionPanel.viewType, subject),
    },
    registry
  );
  skillWorkshopPanel.setMode(authoringMode);
  const authoringProjectRoot = authoringMode === "authoring" && workspaceRoot
    ? path.join(workspaceRoot, "authoring-target")
    : undefined;
  authoringSkillProjectRoot = authoringProjectRoot;
  if (authoringProjectRoot) {
    skillWorkshopPanel.setAuthoringProjectRoot(authoringProjectRoot);
  }
  daemonSkillDiagnosticCollection = vscode.languages.createDiagnosticCollection("openphysics-skill-compose");
  editorSkillDiagnosticCollection = vscode.languages.createDiagnosticCollection("openphysics-skill-source");
  skillDiagnosticsCoordinator = createSkillDiagnosticsCoordinator<BackendClient, SkillDiagnostics>({
    current: () => {
      const client = daemonClient.client;
      return {
        client,
        generation: client?.connectionGeneration ?? "disconnected",
      };
    },
    load: async (client, scope) => {
      try {
        return await client.skillDiagnostics(scope);
      } catch (error) {
        if (
          scope === undefined
          || scope !== authoringSkillProjectRoot
          || !isProjectNotInitializedError(error)
        ) {
          throw error;
        }
        try {
          await client.initializeProject({ project_root: scope });
        } catch (initError) {
          output?.appendLine(
            `OpenPhysics authoring fixture initialization failed: ${formatError(initError)}`,
          );
          throw error;
        }
        return client.skillDiagnostics(scope);
      }
    },
    isNeeded: isSkillDiagnosticsScopeNeeded,
    loading: event => {
      const view = currentWorkshopDiagnosticsView(event.scope);
      workshopDiagnosticsRequest = {
        scope: event.scope,
        key: skillDiagnosticsEventKey(event),
        view,
      };
      if (view) {
        skillWorkshopPanel?.publishDiagnosticsLoading(view);
      }
    },
    result: event => {
      if (event.scope === undefined) {
        publishSkillProblems(event.value);
      }
      const view = workshopDiagnosticsViewForCompletion(event);
      if (view && currentWorkshopDiagnosticsView(event.scope)) {
        const published = skillWorkshopPanel?.publishDiagnosticsResult(view, event.value);
        if (published) {
          workshopDiagnosticsPublication = { view, value: event.value };
        }
      }
    },
    error: event => {
      output?.appendLine(
        `OpenPhysics skill diagnostics fetch failed: ${formatError(event.error)}`,
      );
      workshopDiagnosticsPublication = undefined;
      const view = workshopDiagnosticsViewForCompletion(event);
      if (view && currentWorkshopDiagnosticsView(event.scope)) {
        skillWorkshopPanel?.publishDiagnosticsError(view, event.error);
      }
    },
    disconnected: event => {
      workshopDiagnosticsRequest = undefined;
      workshopDiagnosticsPublication = undefined;
      if (event.scope === undefined) {
        daemonSkillDiagnosticCollection?.clear();
      }
      const view = currentWorkshopDiagnosticsView(event.scope);
      if (view) {
        skillWorkshopPanel?.publishDiagnosticsDisconnected(view);
      }
    },
  });
  // Scope to the workspace folder (RelativePattern) so VSCode does not
  // register a workspace-wide recursive watcher. The leading `**` form
  // forces inotify-style coverage of every directory in the workspace,
  // which is wasteful in any non-OpenPhysics tree and pathological in
  // OneDrive-synced ones.
  const skillSourceWatcher = vscode.workspace.createFileSystemWatcher(
    new vscode.RelativePattern(workspaceRoot, "src/openphysics/skill-source/**/*.md")
  );
  const sourceChangeHandler = createSkillSourceChangeHandler({
    invalidateDiagnostics: invalidateSkillDiagnosticsScopes,
    refreshFast: () => skillWorkshopPanel?.refreshFast(),
    scheduleDiagnostics: scheduleSkillDiagnosticsScopes,
    refreshCatalog: () => authoringCatalog?.refresh(),
    composeFixture: authoringProjectRoot
      ? async () => {
          if (daemonClient.client) {
            await daemonClient.client.composeSkills(authoringProjectRoot);
          }
        }
      : undefined,
    reportError: (message, error) =>
      output?.appendLine(`${message}: ${formatError(error)}`),
  });
  const onSkillSourceChange = () => sourceChangeHandler.handleChange();
  skillSourceWatcher.onDidChange(onSkillSourceChange);
  skillSourceWatcher.onDidCreate(onSkillSourceChange);
  skillSourceWatcher.onDidDelete(onSkillSourceChange);
  if (authoringMode === "authoring") {
    authoringStatusBar = vscode.window.createStatusBarItem(
      vscode.StatusBarAlignment.Right,
      99
    );
    authoringStatusBar.text = "$(book) OpenPhysics: authoring";
    authoringStatusBar.tooltip = "OpenPhysics authoring mode is active.";
    authoringStatusBar.show();
    context.subscriptions.push(authoringStatusBar);
  }
  context.subscriptions.push(
    daemonSkillDiagnosticCollection,
    editorSkillDiagnosticCollection,
    skillSourceWatcher,
    { dispose: () => sourceChangeHandler.dispose() },
    { dispose: () => manager?.dispose() }
  );

  await refresh();
  if (daemonClient.startupScope().signal.reason === WINDOW_CLOSED) return;
  const interval = readDaemonConfig().heartbeatIntervalMs;
  heartbeat = setInterval(() => void tickConnection(), interval);
  context.subscriptions.push({ dispose: () => clearHeartbeat() });
}

async function tickConnection(): Promise<void> {
  if (!manager || !state || !treeProvider) {
    return;
  }
  if (engineStoppedByUser) {
    // The user stopped the engine. Reconnecting here would respawn it behind
    // their back; Start and Restart are the ways back.
    return;
  }
  if (manager.spawnInFlight) {
    // A child is already booting. Refreshing now would drain into a second
    // spawn racing the first one for the project's lock.
    return;
  }
  // No client, or the SSE stream has dropped → reconnect via the full
  // refresh path, which respawns the daemon through connectOrStart when none
  // is reachable.
  const { signal } = daemonClient.startupScope();
  const activeClient = daemonClient.client;
  if (!activeClient || !daemonClient.hasEventStream) {
    await refresh();
  } else {
    // References exist, but a daemon can die (idle, crash, lock takeover) or
    // wedge half-open without the stream surfacing an error. Actively probe
    // liveness each heartbeat; on failure force a clean reconnect so a dead
    // daemon is respawned rather than assumed alive.
    const probe = await daemonClient.probeCurrentClient(activeClient, () => activeClient.health(signal));
    if (signal.aborted) return;
    if (probe.failed && probe.invalidated) {
      output?.appendLine(
        `OpenPhysics engine health check failed: ${formatError(probe.error)}`
      );
      await refresh();
    }
    // The health probe opens a fresh request, so it cannot see a stalled
    // live stream: a daemon can answer /health while the SSE socket
    // sits half-open delivering nothing, leaving panels frozen on stale
    // state. The daemon emits a frame every ~2s; treat prolonged silence
    // as a dead stream and rebuild the connection the same way a failed
    // probe does.
    if (
      daemonClient.eventStreamIsStale(Date.now(), SSE_STALE_MS)
    ) {
      output?.appendLine(
        "OpenPhysics event stream silent beyond the stale threshold; reconnecting."
      );
      daemonClient.stopEvents();
      await refresh();
    }
  }
  // A still-absent client here means the daemon died and could not be respawned.
  // The daemon is normally invisible; surface the fault only when (a) we have
  // actually seen this project's research daemon initialized — never nag in an
  // uninitialized project or the authoring install repo, where a missing daemon is
  // expected and carries no research work — (b) no dashboard is open to show it
  // (the dashboard injects its own daemon-absence item), and (c) once per outage.
  if (signal.aborted) return;
  if (daemonClient.client) {
    daemonDownNotified = false;
  } else if (
    !daemonDownNotified &&
    !dashboardPanel?.isOpen &&
    sawInitializedResearchProject
  ) {
    daemonDownNotified = true;
    const choice = await vscode.window.showWarningMessage(
      state.snapshot().lastError ?? "The OpenPhysics engine stopped responding and could not be restarted automatically.",
      "Restart"
    );
    if (choice === "Restart") {
      await restartDaemon();
    }
  }
}

export function deactivate(): Promise<void> {
  clearHeartbeat();
  clearRefreshTimer();
  degradedFollowUp.dispose();
  hostStateCoordinator?.dispose();
  skillDiagnosticsCoordinator?.dispose();
  lifecycleRunner.cancel();
  daemonClient.terminate();
  const checks = manager?.dispose();
  for (const disposable of globalDisposables.splice(0)) {
    try {
      disposable.dispose();
    } catch {
      // ignore
    }
  }
  return checks ?? Promise.resolve();
}

const degradedFollowUp = new DegradedRefreshFollowUp();
const lifecycleRunner = new LifecycleTaskRunner<boolean>(doRefresh);
const scopedClientProvider = new ScopedClientProvider<BackendClient>(
  () => daemonClient.client,
  refresh,
);
const hostStateDependencies: HostStateMutationDependencies = {
  // Panels are constructed only after activate() installs ExtensionState; keep
  // this provider synchronous so it is safe in view/request publication guards.
  hostStateProvider: () => state!.snapshot().host,
  ensureHostState: () => hostStateCoordinator?.ensure() ?? Promise.resolve(undefined),
  rescanHostState: () => hostStateCoordinator?.rescan() ?? Promise.resolve(undefined),
  invalidateHostState: reason => hostStateCoordinator?.invalidate(reason),
  scheduleHostState: () => hostStateCoordinator?.schedule(),
};

async function refresh(): Promise<void> {
  // A request arriving during a heartbeat/state read queues one follow-up
  // instead of being dropped. During a restart it waits for the protected
  // lifecycle and receives one coalesced post-restart read, so no caller
  // returns while the UI holds the old client or a half-fanned-out snapshot.
  await lifecycleRunner.requestRefresh();
}

async function doRefresh(verified?: DaemonConnection, discoverySignal?: AbortSignal): Promise<void> {
  if (!manager || !state || !treeProvider || engineStoppedByUser) {
    return;
  }
  const beforeHostIdentity = currentHostStateClientSnapshot(
    daemonClient.client,
    state.snapshot(),
    authoringMode === "authoring",
  );
  const hostAlreadyDisconnected = state.snapshot().host.disconnected;
  const scope = daemonClient.startupScope();
  const startup = discoverySignal
    ? { ...scope, signal: AbortSignal.any([scope.signal, discoverySignal]) } : scope;
  const canPublish = () => !startup.signal.aborted && !engineStoppedByUser;
  const result = await refreshExtensionState(
    manager, state, line => output?.appendLine(line), canPublish, startup, verified,
  );
  if (!canPublish()) return;
  daemonClient.replaceClient(result.client);
  if (result.initialized && authoringMode !== "authoring") {
    await registerLayoutRuntime();
  }
  const afterHostIdentity = currentHostStateClientSnapshot(
    daemonClient.client,
    state.snapshot(),
    authoringMode === "authoring",
  );
  if (shouldPublishHostDisconnect(
    beforeHostIdentity,
    afterHostIdentity,
    hostAlreadyDisconnected,
  )) {
    // Clear cross-generation/scope display state immediately. Slow loading is
    // still detached until the fast snapshot and panel fan-out finish below.
    hostStateCoordinator?.disconnect();
  }
  // Every state read republishes the project-initialized context key, so the
  // walkthrough's "Create your first project" step completes on the project
  // actually existing rather than on the setup command having been invoked.
  publishProjectInitialized(state.snapshot(), (key, value) => {
    void vscode.commands.executeCommand("setContext", key, value);
  });
  const snapshot = state.snapshot();
  if (result.initialized && snapshot.settings && !cartographyEnabled(snapshot)) {
    clusterGraphPanel?.close();
  }
  // Some of this snapshot is missing because a read failed. Read once more in a
  // few seconds rather than leaving the panels half-empty until the heartbeat
  // comes round; the follow-up cannot arm another (see DegradedRefreshFollowUp).
  degradedFollowUp.consider(state.snapshot(), refresh);
  // `result.initialized` is also true in authoring mode (the install repo's health
  // is marker-based), so exclude it explicitly — only a real research project arms
  // the daemon-down notification.
  if (result.initialized && authoringMode !== "authoring") {
    sawInitializedResearchProject = true;
  }
  const activeClient = daemonClient.client;
  if (activeClient) {
    // SSE is project-state-independent (the /events endpoint streams
    // regardless of init state), so subscribe as soon as we have a
    // daemon connection. This is also how `skill_library_reloaded`
    // events reach the authoring-mode catalog before the user has run
    // initialize_project.
    startEvents(activeClient);
  }
  // Authoring-mode language features (catalog + completion / hover /
  // definition / diagnostics) read built-in skill source from package
  // resources, so they don't depend on the ambient `.openphysics/` project
  // being initialized. Wire them up as soon as we have a daemon
  // connection — even on a fresh clone where the user hasn't run
  // initialize_project yet.
  if (activeClient && authoringMode === "authoring" && !authoringCatalog) {
    authoringCatalog = new AuthoringCatalog(activeClient);
    void authoringCatalog.refresh().then(() => updateAuthoringStatusBar());
    authoringCatalog.onDidChange(() => updateAuthoringStatusBar());
    const ws = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath ?? "";
    registerLanguageProviders(authoringCatalog, activeClient, ws);
  }
  if (!activeClient) {
    skillDiagnosticsCoordinator?.disconnect();
  }
  renderStatus();
  treeProvider.refresh();
  await Promise.all([
    scopedClientProvider.runPanelFanout(() => graphPanel?.refresh().catch(() => undefined)),
    scopedClientProvider.runPanelFanout(() => nodeInspectorPanel?.refresh().catch(() => undefined)),
    scopedClientProvider.runPanelFanout(() => proposalPanel?.refresh().catch(() => undefined)),
    scopedClientProvider.runPanelFanout(() => auditPanel?.refresh().catch(() => undefined)),
    scopedClientProvider.runPanelFanout(() => projectGuidancePanel?.refresh().catch(() => undefined)),
    scopedClientProvider.runPanelFanout(() => projectPanel?.refresh().catch(() => undefined)),
    scopedClientProvider.runPanelFanout(() => skillWorkshopPanel?.refreshFast().catch(() => undefined)),
    scopedClientProvider.runPanelFanout(() => attributionPanel?.refreshFast().catch(() => undefined)),
  ]);
  if (activeClient) {
    // This is deliberately detached: no lifecycle or panel-fast promise owns
    // the slow readiness/capabilities request.
    eventPolicy?.fastLifecycleCompleted();
  }
}

function publishHostState(event: HostStateEvent): void {
  state?.publishHostState(event);
  const host = state?.snapshot().host;
  if (host) {
    // Each panel owns its view/disposal epoch. The shell supplies only the
    // coordinator-guarded snapshot after state publication has committed.
    settingsPanel?.publishHostState(host);
    wizardPanel?.publishHostState(host);
    attributionPanel?.publishHostState(host);
  }
  if (event.type === "error") {
    output?.appendLine(`OpenPhysics host readiness fetch failed: ${formatError(event.error)}`);
  }
  renderStatus();
  treeProvider?.refresh();
}

async function refreshAfterHostMutation(
  diagnostics: "ambient" | "all" = "ambient",
): Promise<void> {
  // Mutation commands call this after the backend write succeeds, making
  // invalidation synchronous with the shell's success observation. A provider
  // setup action calls it after one that threw as well: the action can have
  // written some of its files before it raised.
  hostStateCoordinator?.invalidate();
  if (diagnostics === "all") {
    invalidateSkillDiagnosticsScopes();
  } else {
    invalidateAmbientSkillDiagnostics();
  }
  await refresh();
}

function invalidateAmbientSkillDiagnostics(): void {
  if (workshopDiagnosticsRequest?.scope === undefined) {
    workshopDiagnosticsRequest = undefined;
  }
  skillDiagnosticsCoordinator?.invalidate(undefined);
}

function invalidateSkillDiagnosticsScopes(): void {
  workshopDiagnosticsRequest = undefined;
  skillDiagnosticsCoordinator?.invalidate(undefined);
  if (authoringSkillProjectRoot) {
    // Keep a closed authoring view's cache honest without waking that scope.
    skillDiagnosticsCoordinator?.invalidate(authoringSkillProjectRoot);
  }
}

function scheduleSkillDiagnosticsScopes(): void {
  scheduleAmbientSkillDiagnostics();
  const view = currentWorkshopDiagnosticsView(authoringSkillProjectRoot);
  if (view?.projectRoot !== undefined) {
    skillDiagnosticsCoordinator?.schedule(view.projectRoot);
  }
}

function scheduleAmbientSkillDiagnostics(): void {
  skillDiagnosticsCoordinator?.schedule(undefined);
}

function isSkillDiagnosticsScopeNeeded(scope: string | undefined): boolean {
  return scope === undefined || currentWorkshopDiagnosticsView(scope) !== undefined;
}

function currentWorkshopDiagnosticsView(
  scope: string | undefined,
): WorkshopDiagnosticsScope | undefined {
  if (!skillWorkshopPanel?.isOpen) {
    return undefined;
  }
  const view = skillWorkshopPanel.currentDiagnosticsScope();
  return view.projectRoot === scope ? view : undefined;
}

function skillDiagnosticsEventKey(event: SkillDiagnosticsEvent): string {
  return JSON.stringify([event.scope ?? null, event.generation, event.epoch]);
}

function workshopDiagnosticsViewForCompletion(
  event: SkillDiagnosticsEvent,
): WorkshopDiagnosticsScope | undefined {
  const key = skillDiagnosticsEventKey(event);
  if (workshopDiagnosticsRequest?.key !== key) {
    // A cache hit has no loading hook, so bind it to the currently open view.
    return currentWorkshopDiagnosticsView(event.scope);
  }
  const view = workshopDiagnosticsRequest.view;
  workshopDiagnosticsRequest = undefined;
  return view;
}

function wasWorkshopDiagnosticsPublished(
  view: WorkshopDiagnosticsScope,
  value: SkillDiagnostics,
): boolean {
  const published = workshopDiagnosticsPublication;
  return published?.value === value
    && published.view.viewEpoch === view.viewEpoch
    && published.view.mode === view.mode
    && published.view.projectRoot === view.projectRoot;
}

function publishSkillProblems(payload: SkillDiagnostics): void {
  const entries: Array<[vscode.Uri, vscode.Diagnostic[]]> =
    mapSkillDiagnosticsToProblems(payload).map(file => [
      vscode.Uri.file(file.path),
      file.diagnostics.map(problem => {
        const diagnostic = new vscode.Diagnostic(
          new vscode.Range(0, 0, 0, 0),
          problem.message,
          problem.severity === "warning"
            ? vscode.DiagnosticSeverity.Warning
            : vscode.DiagnosticSeverity.Error,
        );
        diagnostic.source = problem.source;
        if (problem.code !== undefined) {
          diagnostic.code = problem.code;
        }
        return diagnostic;
      }),
    ]);
  if (daemonSkillDiagnosticCollection) {
    replaceDiagnosticCollection(daemonSkillDiagnosticCollection, entries);
  }
}

async function startDaemon(): Promise<void> {
  await startFreshDaemon("OpenPhysics engine connected.", false);
}

async function restartDaemon(): Promise<void> {
  await startFreshDaemon(ENGINE_RESTARTED_MESSAGE);
}

/** How long the extension gives the engine to confirm it stopped.
 *
 * The engine drains its open connections for at most 5 s and then waits out its
 * in-flight work for at most 120 s, and this is a margin past the pair, so the
 * extension never gives up before the engine has. */
const ENGINE_STOP_CONFIRM_MS = 130_000;

/** Ask the engine to shut down and stop respawning it until Start or Restart. */
async function stopDaemon(): Promise<void> {
  if (engineStopping) return;
  output?.appendLine("OpenPhysics engine stop requested.");
  engineStoppedByUser = true;
  engineStopping = true;
  const signal = daemonClient.beginStop();
  const ownsStop = () => !signal.aborted && engineStoppedByUser;
  const stoppingManager = manager;
  const unready = stoppingManager?.stopTarget();
  const targets = unready ? [unready] : [];
  renderStatus();
  let stopped = true;
  try {
    await stoppingManager?.waitForChecks();
    if (!ownsStop()) return;
    const clients = daemonClient.heldClientsForStop();
    const owned = stoppingManager?.ownedPreInitClient();
    if (owned) clients.push(owned);
    const generations = new Set<string>();
    for (const client of clients) {
      if (!ownsStop()) return;
      if (generations.has(client.connectionGeneration)) continue;
      daemonClient.releaseStopClient(client);
      if (stoppingManager && !stoppingManager.canRequestShutdown(client)) continue;
      generations.add(client.connectionGeneration);
      try {
        const target = stoppingManager?.stopTarget(client);
        if (target) targets.push(target);
        else if (stoppingManager) stopped = false;
        await client.shutdownDaemon();
      } catch (error) {
        // The engine may have gone before the request landed, which is the
        // outcome asked for. Record it and carry on tearing the client down.
        output?.appendLine(
          `OpenPhysics engine shutdown request failed: ${formatError(error)}`
        );
      }
    }
    if (!ownsStop()) return;
    skillDiagnosticsCoordinator?.disconnect();
    hostStateCoordinator?.disconnect();
    // The route answers as soon as it has set the shutdown flag; the engine
    // then holds its own shutdown until the compose pass or environment
    // rebuild already writing into the project has settled. Rendering the
    // stopped state here would tell a user who stopped the engine to move the
    // project, or to edit the agent files by hand, that a writer they are
    // racing is gone.
    if (stoppingManager) {
      const confirmations = await Promise.all(targets.map(target =>
        stoppingManager.waitForStopped(ENGINE_STOP_CONFIRM_MS, target, signal)));
      stopped &&= confirmations.every(Boolean);
    }
  } catch (error) {
    stopped = false;
    output?.appendLine(`OpenPhysics engine stop failed: ${formatError(error)}`);
  } finally {
    if (!signal.aborted) engineStopping = false;
  }
  if (!ownsStop()) return;
  if (!stopped) {
    // Never a spinner that does not end: the stopped state is rendered anyway,
    // and the one thing the extension does not know goes on the record.
    output?.appendLine(
      "OpenPhysics engine did not confirm it stopped; it may still be finishing "
        + "work in the project."
    );
  }
  // A deliberate stop is not a fault: no `lastError`, so no error row and no
  // outage notification. The status bar's disconnected state is the record the
  // user sees, and Start Engine is the way back.
  state?.update({
    connected: false,
    connection: undefined,
    degraded: false,
    lastError: undefined,
  });
  daemonDownNotified = false;
  renderStatus();
  treeProvider?.refresh();
}

async function startFreshDaemon(successMessage?: string, replace = true): Promise<boolean> {
  if (engineStoppedByUser || lifecycleRunner.restarting) daemonClient.cancelStartup();
  engineStoppedByUser = false;
  engineStopping = false;
  const { signal } = daemonClient.startupScope();
  return lifecycleRunner.runRestart((refreshAfterRestart, isRestartActive) =>
    doStartFreshDaemon(refreshAfterRestart, () => isRestartActive() && !signal.aborted, successMessage, replace), replace && !manager?.spawnInFlight
  );
}

async function doStartFreshDaemon(
  refreshAfterRestart: (connection: DaemonConnection) => Promise<void>,
  isRestartActive: () => boolean,
  successMessage?: string,
  replace = true,
): Promise<boolean> {
  if (!isRestartActive() || !manager || !state || !treeProvider) {
    return false;
  }
  // The connection the user is currently working against. It is deliberately
  // left installed while the replacement boots: discarding it up front is what
  // made every panel and command unusable for the whole spawn, even though the
  // old daemon usually keeps serving until the new one publishes its lock.
  const incumbent = daemonClient.client;
  // An explicit Start/Restart gets a fresh spawn attempt.
  manager.resetSpawnBackoff();
  const startup = daemonClient.startupScope();
  try {
    const connection = replace ? await manager.startDaemon(startup) : await manager.connectOrStart(startup);
    const started = manager.createClient(connection, false);
    if (!isRestartActive() || startup.signal.aborted) return false;
    // This lifecycle-owned bypass performs the authoritative post-spawn read,
    // atomically installing the new client and SSE stream before restart ends.
    // The generation change it produces is what publishes the single host-state
    // disconnect boundary, via shouldPublishHostDisconnect in doRefresh.
    await refreshAfterRestart(connection);
    const installed = daemonClient.client;
    if (!isRestartActive()) return false;
    const reason = state.snapshot().lastError;
    if (!installed && reason) throw new Error(reason);
    if (!installed || (
      installed !== started && installed.connectionGeneration !== started.connectionGeneration
    )) {
      return false;
    }
    if (successMessage) {
      vscode.window.showInformationMessage(connection.source === "override" ? "OpenPhysics engine connected." : successMessage);
    }
    return true;
  } catch (error) {
    if (!isRestartActive() || engineStoppedByUser) {
      return false;
    }
    // A failed spawn is not evidence that the incumbent died. Probe it before
    // tearing down a connection that may still be serving; probeCurrentClient
    // only invalidates when the probed client is still the installed one.
    const probe = incumbent
      ? await daemonClient.probeCurrentClient(incumbent, () => incumbent.health())
      : undefined;
    if (!isRestartActive() || engineStoppedByUser) {
      return false;
    }
    const outcome = classifyRestartFailure(Boolean(incumbent), probe?.failed === false);
    if (outcome.retainIncumbent) {
      // Restart never clears the incumbent, but the heartbeat is not serialized
      // against restart: an unrelated probe that failed while the spawn was in
      // flight will have cleared it. Reinstalling the connection we just proved
      // healthy keeps "still connected" true rather than merely displayed.
      // replaceClient is idempotent when it is already the installed client.
      daemonClient.replaceClient(incumbent);
      output?.appendLine(
        "OpenPhysics engine restart failed; keeping the previous engine connection, which is still responding.",
      );
      vscode.window.showErrorMessage(
        `OpenPhysics engine failed to restart: ${formatError(error)}. The previous engine is still connected.`,
      );
      renderStatus();
      treeProvider.refresh();
      return false;
    }
    skillDiagnosticsCoordinator?.disconnect();
    hostStateCoordinator?.disconnect();
    state.markDisconnected(error);
    vscode.window.showErrorMessage(`OpenPhysics engine failed to start: ${formatError(error)}`);
    renderStatus();
    treeProvider.refresh();
    return false;
  }
}

async function getClient(): Promise<BackendClient | undefined> {
  return scopedClientProvider.getClient();
}

async function openGraphViewer(focusLabel?: string): Promise<void> {
  const label = typeof focusLabel === "string" ? focusLabel : undefined;
  // Only a supplied subject is recorded: every one of these panels treats an
  // absent argument as "keep what you are showing", and so must a revival.
  if (label !== undefined) {
    rememberRevivalSubject(GraphPanel.viewType, label);
  }
  await graphPanel?.open(label);
}


async function openNodeInspector(label?: string): Promise<void> {
  if (label !== undefined) {
    rememberRevivalSubject(NodeInspectorPanel.viewType, label);
  }
  await nodeInspectorPanel?.open(label);
}

async function openProposalReview(proposalId?: number): Promise<void> {
  const focusId = typeof proposalId === "number" ? proposalId : undefined;
  if (focusId !== undefined) {
    rememberRevivalSubject(ProposalPanel.viewType, focusId);
  }
  await proposalPanel?.open(focusId);
}

async function openAuditView(): Promise<void> {
  await auditPanel?.open();
}

async function openProjectGuidance(entryId?: string): Promise<void> {
  const entry = entryId || undefined;
  if (entry !== undefined) {
    rememberRevivalSubject(ProjectGuidancePanel.viewType, entry);
  }
  await projectGuidancePanel?.open(entry);
}

async function openSettings(target?: string | SettingsFocus): Promise<void> {
  await settingsPanel?.open(target);
}

async function openSkillWorkshop(): Promise<void> {
  if (!skillWorkshopPanel) {
    return;
  }
  await skillWorkshopPanel.open();
  const view = skillWorkshopPanel.currentDiagnosticsScope();
  void skillDiagnosticsCoordinator?.ensure(view.projectRoot)
    .then(value => {
      if (
        value
        && !wasWorkshopDiagnosticsPublished(view, value)
        && currentWorkshopDiagnosticsView(view.projectRoot)
      ) {
        const published = skillWorkshopPanel?.publishDiagnosticsResult(view, value);
        if (published) {
          workshopDiagnosticsPublication = { view, value };
        }
      }
    })
    .catch(error => {
      output?.appendLine(
        `OpenPhysics skill diagnostics coordination failed: ${formatError(error)}`,
      );
    });
}

async function openDashboard(): Promise<void> {
  await dashboardPanel?.open();
}

async function openDashboardAtTarget(targetId: string): Promise<void> {
  await dashboardPanel?.openAtTarget(targetId);
}

async function openCommsBrowser(filter?: CommsFilter): Promise<void> {
  if (filter !== undefined) {
    rememberRevivalSubject(CommsBrowserPanel.viewType, filter);
  }
  await commsBrowserPanel?.open(filter);
}

async function openClusterGraph(): Promise<void> {
  await availableClusterGraphPanel()?.open();
}

function availableClusterGraphPanel(): ClusterGraphPanel | undefined {
  return cartographyEnabled(state?.snapshot()) ? clusterGraphPanel : undefined;
}

/** The sharing panel, on the origin a focus names — an arrival item's, with the
 *  checkpoints it lists — or where it last stood. */
async function openSharing(focus?: SharingFocus): Promise<void> {
  const target = focus && typeof focus === "object" ? focus : {};
  if (typeof target.originId === "string" && target.originId) {
    rememberRevivalSubject(SharingPanel.viewType, target.originId);
  }
  await sharingPanel?.open(target);
}

/**
 * The user guide, in the editor's Markdown preview — the mechanism that
 * follows the guide's relative links from page to page. `docs/` is a build
 * output: the release build copies the repository's guide into the extension
 * directory at package time, so an installed extension always carries it. A
 * source checkout launched through the Extension Development Host has no copy,
 * and there the guide is the one in the workspace that IS the repository —
 * authoring mode's marker is what says so.
 */
async function openUserGuide(
  extensionPath: string,
  workspaceRoot: string | undefined
): Promise<void> {
  const bundled = path.join(extensionPath, "docs", "README.md");
  if (fs.existsSync(bundled)) {
    await vscode.commands.executeCommand("markdown.showPreview", vscode.Uri.file(bundled));
    return;
  }
  if (authoringMode === "authoring" && workspaceRoot) {
    const source = path.join(workspaceRoot, "docs", "README.md");
    if (fs.existsSync(source)) {
      await vscode.commands.executeCommand("markdown.showPreview", vscode.Uri.file(source));
      return;
    }
  }
  vscode.window.showErrorMessage(
    "The OpenPhysics user guide is not installed with this extension."
  );
}

/**
 * Every panel whose editor VS Code may hand back after the extension host that
 * opened it went away. The list is the registry — a view type missing from it
 * revives into nothing and its editor closes — and each entry reopens through
 * the panel's own open path, so a revived panel lands where a freshly opened
 * one does, on the subject it last carried.
 */
function revivablePanels(): RevivablePanel[] {
  const root = workspaceRootPath();
  return [
    panelEntry({
      viewType: DashboardPanel.viewType,
      target: () => dashboardPanel,
      load: (p) => p.open(),
    }),
    panelEntry({
      viewType: GraphPanel.viewType,
      target: () => graphPanel,
      load: (p) => p.open(revivalSubject<string>(GraphPanel.viewType)),
    }),
    panelEntry({
      viewType: NodeInspectorPanel.viewType,
      target: () => nodeInspectorPanel,
      load: (p) => p.open(revivalSubject<string>(NodeInspectorPanel.viewType)),
    }),
    panelEntry({
      viewType: ProposalPanel.viewType,
      target: () => proposalPanel,
      load: (p) => p.open(revivalSubject<number>(ProposalPanel.viewType)),
    }),
    panelEntry({
      viewType: CommsBrowserPanel.viewType,
      target: () => commsBrowserPanel,
      load: (p) => p.open(revivalSubject<CommsFilter>(CommsBrowserPanel.viewType)),
    }),
    panelEntry({
      viewType: ProjectGuidancePanel.viewType,
      target: () => projectGuidancePanel,
      load: (p) => p.open(revivalSubject<string>(ProjectGuidancePanel.viewType)),
    }),
    panelEntry({
      // A setting target scrolls the page during that open. Revival opens
      // Settings without a target.
      viewType: SettingsPanel.viewType,
      target: () => settingsPanel,
      load: (p) => p.open(),
    }),
    panelEntry({
      viewType: ProjectPanel.viewType,
      target: () => projectPanel,
      load: (p) => p.open(),
    }),
    panelEntry({
      viewType: AuditPanel.viewType,
      target: () => auditPanel,
      load: (p) => p.open(),
    }),
    panelEntry({
      viewType: ClusterGraphPanel.viewType,
      target: availableClusterGraphPanel,
      load: (p) => p.open(),
    }),
    panelEntry({
      viewType: SharingPanel.viewType,
      target: () => sharingPanel,
      load: (p) => p.open({ originId: revivalSubject<string>(SharingPanel.viewType) }),
    }),
    panelEntry({
      // A unit's inspection reopens on its unit and a contents listing on its
      // checkpoint; a choice's comparison, of a preview a new host does not
      // hold, records no subject and its editor closes.
      viewType: SharingInspectionPanel.viewType,
      target: () =>
        revivalSubject<SharingInspectionSubject>(SharingInspectionPanel.viewType)
          ? sharingPanel?.inspectionPanel
          : undefined,
      load: async () =>
        sharingPanel?.reopenInspection(revivalSubject<SharingInspectionSubject>(SharingInspectionPanel.viewType)),
    }),
    panelEntry({
      // Through the command, not the panel's own open: the workshop pairs its
      // open with a diagnostics fetch, and a revived one owes the user the same
      // problems list.
      viewType: SkillWorkshopPanel.viewType,
      target: () => skillWorkshopPanel,
      load: () => openSkillWorkshop(),
    }),
    panelEntry({
      viewType: AttributionPanel.viewType,
      target: () => ensureAttributionPanel(),
      load: (p) => p.open(),
    }),
    panelEntry({
      viewType: WizardPanel.viewType,
      target: () => ensureWizardPanel(bootstrapWizardClient, root),
      load: (p) => p.open(revivalSubject<1 | 2>(WizardPanel.viewType)),
    }),
    panelEntry({
      viewType: LiteraturePanel.viewType,
      target: () => ensureLiteraturePanel(root),
      load: (p) => p.open(),
    }),
    panelEntry({
      viewType: ReferencesViewPanel.viewType,
      target: () => ensureReferencesViewPanel(root),
      load: (p) => p.open(),
    }),
    panelEntry({
      viewType: PredicatePlaygroundPanel.viewType,
      target: () => ensurePredicatePlaygroundPanel(root),
      load: (p) => p.open(),
    }),
    panelEntry({
      viewType: SubstitutionInspectorPanel.viewType,
      target: () => ensureSubstitutionInspectorPanel(root),
      load: (p) => p.open(),
    }),
  ];
}

/** Hand a revived editor to the instance that owns its view type. `false` when
 *  there is no such instance — an unrelated workspace, a project that never
 *  finished setup, an engine the panel needs and cannot reach. */
async function reviveInto<T extends OpenPhysicsWebviewPanel>(
  target: T | undefined,
  panel: vscode.WebviewPanel,
  load: (panel: T) => Promise<void>,
): Promise<boolean> {
  if (!target) {
    return false;
  }
  await target.reviveWith(panel, () => load(target));
  return true;
}

/** Reopen a panel where its orphaned editor stood; `false` under the same
 *  conditions as `reviveInto`, and the orphan then stays closed. */
async function reopenInto<T extends OpenPhysicsWebviewPanel>(
  target: T | undefined,
  viewColumn: vscode.ViewColumn,
  load: (panel: T) => Promise<void>,
): Promise<boolean> {
  if (!target) {
    return false;
  }
  await target.reopenAt(viewColumn, () => load(target));
  return true;
}

/** One registry entry: the instance that owns a view type and its open path,
 *  from which both ways an editor comes back are derived. */
function panelEntry<T extends OpenPhysicsWebviewPanel>(entry: {
  viewType: string;
  target: () => T | undefined | Promise<T | undefined>;
  load: (panel: T) => Promise<void>;
}): RevivablePanel {
  return {
    viewType: entry.viewType,
    revive: async (panel) => reviveInto(await entry.target(), panel, entry.load),
    reopen: async (viewColumn) => reopenInto(await entry.target(), viewColumn, entry.load),
  };
}

/** The panel on the current client, or nothing when the engine is unreachable.
 *  Shared by the command and by revival, which must not raise a toast. */
async function ensurePredicatePlaygroundPanel(
  workspaceRoot: string | undefined,
): Promise<PredicatePlaygroundPanel | undefined> {
  const client = await getClient();
  if (!client) {
    return undefined;
  }
  if (!predicatePlaygroundPanel) {
    predicatePlaygroundPanel = new PredicatePlaygroundPanel({
      client,
      workspaceRoot,
      appendLine: line => output?.appendLine(line),
    });
  } else {
    predicatePlaygroundPanel.setClient(client);
  }
  return predicatePlaygroundPanel;
}

async function openPredicatePlayground(workspaceRoot: string | undefined): Promise<void> {
  const panel = await ensurePredicatePlaygroundPanel(workspaceRoot);
  if (!panel) {
    vscode.window.showErrorMessage("The OpenPhysics engine is not connected.");
    return;
  }
  await panel.open();
}

/** The panel on the current client, or nothing when the engine is unreachable.
 *  Shared by the command and by revival, which must not raise a toast. */
async function ensureSubstitutionInspectorPanel(
  workspaceRoot: string | undefined,
): Promise<SubstitutionInspectorPanel | undefined> {
  const client = await getClient();
  if (!client) {
    return undefined;
  }
  if (!substitutionInspectorPanel) {
    substitutionInspectorPanel = new SubstitutionInspectorPanel({
      client,
      workspaceRoot,
      appendLine: line => output?.appendLine(line),
    });
  } else {
    substitutionInspectorPanel.setClient(client);
  }
  return substitutionInspectorPanel;
}

async function openSubstitutionInspector(workspaceRoot: string | undefined): Promise<void> {
  const panel = await ensureSubstitutionInspectorPanel(workspaceRoot);
  if (!panel) {
    vscode.window.showErrorMessage("The OpenPhysics engine is not connected.");
    return;
  }
  await panel.open();
}

/** The panel on the current client, or nothing when the engine is unreachable.
 *  Shared by the command and by revival, which must not raise a toast. */
async function ensureReferencesViewPanel(
  workspaceRoot: string | undefined,
): Promise<ReferencesViewPanel | undefined> {
  const client = await getClient();
  if (!client) {
    return undefined;
  }
  if (!referencesViewPanel) {
    referencesViewPanel = new ReferencesViewPanel({
      client,
      workspaceRoot,
      appendLine: line => output?.appendLine(line),
    });
  } else {
    referencesViewPanel.setClient(client);
  }
  return referencesViewPanel;
}

async function openReferencesView(workspaceRoot: string | undefined): Promise<void> {
  const panel = await ensureReferencesViewPanel(workspaceRoot);
  if (!panel) {
    vscode.window.showErrorMessage("The OpenPhysics engine is not connected.");
    return;
  }
  await panel.open();
}

/** The panel on the current client, or nothing when the engine is unreachable.
 *  Shared by the command and by revival, which must not raise a toast. */
async function ensureLiteraturePanel(
  workspaceRoot: string | undefined,
): Promise<LiteraturePanel | undefined> {
  const client = await getClient();
  if (!client) {
    return undefined;
  }
  if (!literaturePanel) {
    literaturePanel = new LiteraturePanel({
      context: extensionContext!,
      client,
      workspaceRoot,
      openPdf: (path, page) => openLiteraturePdf(path, page, line => output?.appendLine(line)),
      appendLine: line => output?.appendLine(line),
    });
  } else {
    literaturePanel.setClient(client);
  }
  return literaturePanel;
}

async function openLiterature(workspaceRoot: string | undefined): Promise<void> {
  const panel = await ensureLiteraturePanel(workspaceRoot);
  if (!panel) {
    vscode.window.showErrorMessage("The OpenPhysics engine is not connected.");
    return;
  }
  await panel.open();
}

async function attributionClientProvider(): Promise<BackendClient> {
  const client = await getClient();
  if (!client) {
    const message = "The OpenPhysics engine is not connected.";
    vscode.window.showErrorMessage(message);
    throw new Error(message);
  }
  return client;
}

function ensureAttributionPanel(): AttributionPanel {
  if (!attributionPanel) {
    attributionPanel = new AttributionPanel({
      clientProvider: attributionClientProvider,
      appendLine: line => output?.appendLine(line),
      hostDependencies: hostStateDependencies,
    });
  }
  return attributionPanel;
}

async function openAttributionResolution(): Promise<void> {
  await ensureAttributionPanel().open();
}

/** The daemon manager for a workspace whose activation is deferred, built on
 *  demand from the pending activation's root so the wizard can reach an
 *  engine before the project is activated. */
function ensureDeferredManager(): DaemonManager | undefined {
  if (!manager && pendingActivation) {
    manager = new DaemonManager({
      workspaceRoot: pendingActivation.workspaceRoot,
      config: readDaemonConfig(),
      frontendVersion: frontendVersion(),
      appendLine: line => output?.appendLine(line)
    });
  }
  return manager;
}

async function bootstrapWizardClient(): Promise<BackendClient | undefined> {
  if (engineStoppedByUser) return undefined;
  // Lazily resolve a daemon client for the wizard. Step-1 display needs none;
  // this fires when the wizard submits Step 1 (the init), spawning the daemon at
  // that point. Once the project is activated it falls through to the shared
  // refresh path (used by Step 2 and reinit / authoring mode).
  const route = wizardClientRoute({
    hasClient: daemonClient.client !== undefined,
    activationCompleted: projectActivationCompleted,
    canConnect: manager !== undefined || pendingActivation !== undefined,
  });
  if (route === "current") {
    return daemonClient.client;
  }
  if (route === "refresh") {
    await refresh();
    return daemonClient.client;
  }
  const deferred = route === "connect" ? ensureDeferredManager() : undefined;
  if (!deferred) {
    return undefined;
  }
  // Before activation the daemon lifecycle primitive is driven directly;
  // completeProjectActivation runs its own refresh once activation lands.
  //
  // A spawn failure propagates: the wizard is the caller, and it can say why
  // the engine would not start — an incomplete install reads very differently
  // from an engine that died — where a toast can only announce it and leave the
  // panel showing a bare "not connected".
  const startup = daemonClient.startupScope();
  const connection = await deferred.connectOrStart(startup);
  if (startup.signal.aborted) return undefined;
  daemonClient.replaceClient(deferred.createClient(connection));
  return daemonClient.client;
}

async function initializeProject(): Promise<void> {
  // Authoring mode (the install repo, marked by `.openphysics-marker/`) is not a
  // research project; running the setup wizard would scaffold `.openphysics/` into
  // the install tree. Refuse, so the command is inert even if invoked straight
  // from the command palette.
  if (authoringMode === "authoring") {
    vscode.window.showWarningMessage(
      "OpenPhysics is in authoring mode (the install repo); the project setup " +
        "wizard is disabled here. Use the OpenPhysics authoring tools in the sidebar."
    );
    return;
  }
  // The workspace was opened without a `.openphysics/` directory, so we
  // deferred most activation. Bring up just enough infrastructure
  // (DaemonManager) to drive the init request. The daemon itself is spawned
  // lazily by `bootstrapWizardClient` when the wizard submits Step 1 — so Step 1
  // (pure preference collection) never needs a daemon, abandoning the wizard
  // there spawns nothing, and a daemon/Python fault surfaces as an "Initialize"
  // error on the button rather than as a wizard that won't open.
  if (!ensureDeferredManager()) {
    vscode.window.showErrorMessage("OpenPhysics: no workspace open.");
    return;
  }
  const workspaceRoot =
    pendingActivation?.workspaceRoot ?? vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
  // An initialized project has no page 1 to fill in: the wizard opens on page
  // 2 — the import list and the project fields — and re-runs nothing on the
  // way in.
  const step = workspaceRoot && isOpenPhysicsProject(workspaceRoot) ? 2 : undefined;
  await ensureWizardPanel(bootstrapWizardClient, workspaceRoot).open(step);
}

/** Build the singleton wizard panel (if absent), wired to a client provider and
 *  workspace root. Both the fresh-init path and the "finish setup" resume path
 *  share one Step-1-marker / Step-2-commit lifecycle. */
function ensureWizardPanel(
  clientProvider: () => Promise<BackendClient | undefined>,
  workspaceRoot: string | undefined
): WizardPanel {
  if (wizardPanel) {
    return wizardPanel;
  }
  wizardPanel = new WizardPanel({
    context: extensionContext!,
    clientProvider: async () => {
      const client = await clientProvider();
      const reason = state?.snapshot().lastError;
      if (!client && reason) throw new Error(reason);
      return client;
    },
    workspaceRoot,
    appendLine: line => output?.appendLine(line),
    hostDependencies: hostStateDependencies,
    providerCapabilities: () => state?.snapshot().provider,
    onInitialized: async () => {
      // Step 1 succeeded: `.openphysics/` exists and provider setup ran. Mark
      // setup as still-in-progress so a reload before Step 2 resumes the wizard
      // rather than treating the half-configured project as ready, then bring up
      // the rest of the extension so the dashboards/SSE populate during Step 2.
      markSetupIncomplete(true);
      await runWithWizardLifecycleHostScheduleSuppressed(async () => {
        if (pendingActivation) {
          const { context, workspaceRoot: root } = pendingActivation;
          await completeProjectActivation(context, root);
        } else {
          await refresh();
        }
      });
    },
    onCompleted: async () => {
      // Step 2 atomically committed; setup is done. Clear the in-progress flag
      // and the "finish setup" welcome, then bring the user straight to the
      // dashboard instead of leaving them on an empty editor.
      markSetupIncomplete(false);
      void vscode.commands.executeCommand("setContext", "openphysics.setupIncomplete", false);
      await runWithWizardLifecycleHostScheduleSuppressed(refresh);
      await openDashboard();
      vscode.window.showInformationMessage("OpenPhysics project ready.");
    },
  });
  return wizardPanel;
}

async function runWithWizardLifecycleHostScheduleSuppressed<T>(
  run: () => T | Promise<T>,
): Promise<T> {
  const policy = eventPolicy;
  return policy
    ? policy.runWithLifecycleHostScheduleSuppressed(run)
    : Promise.resolve(run());
}

/** Resume an interrupted setup (Step 1 done, Step 2 never committed): bring the
 *  already-initialized project fully online, clear the "finish setup" welcome,
 *  and reopen the wizard on Step 2 with the daemon-persisted draft. */
async function finishSetup(): Promise<void> {
  if (authoringMode === "authoring") {
    return;
  }
  const root = pendingActivation?.workspaceRoot ?? workspaceRootPath();
  if (pendingActivation) {
    const { context, workspaceRoot: activationRoot } = pendingActivation;
    await completeProjectActivation(context, activationRoot);
  } else {
    await refresh();
  }
  void vscode.commands.executeCommand("setContext", "openphysics.setupIncomplete", false);
  await ensureWizardPanel(getClient, root).open(2);
}

async function showProviderStatus(): Promise<void> {
  await refresh();
  const host = await hostStateCoordinator?.ensure();
  const snapshot = state?.snapshot();
  if (!snapshot?.provider || !host) {
    vscode.window.showInformationMessage("Provider status is unavailable until the project is initialized.");
    return;
  }
  output?.appendLine("Provider status:");
  output?.appendLine(JSON.stringify(snapshot.provider, null, 2));
  output?.appendLine("Capabilities:");
  output?.appendLine(JSON.stringify(host.capabilities, null, 2));
  output?.show();
}

async function runProviderSetupAction(actionId?: string): Promise<void> {
  await refresh();
  const snapshot = state?.snapshot();
  const actions = snapshot?.provider?.setup_actions ?? [];
  const activeClient = daemonClient.client;
  if (!activeClient || actions.length === 0) {
    vscode.window.showInformationMessage("No provider setup actions are available.");
    return;
  }
  let selected = actionId;
  if (!selected) {
    const picked = await vscode.window.showQuickPick(
      actions.map(action => ({
        label: action.label,
        description: `${action.provider}${action.requires_confirmation ? " (requires confirmation)" : ""}`,
        action
      })),
      { title: "OpenPhysics Provider Setup Action" }
    );
    // An action picked here is asked about as the Settings panel's button asks;
    // one named by the caller was asked about where it was chosen.
    if (!picked || !(await confirmSetupAction(picked.action))) {
      return;
    }
    selected = picked.action.id;
  }
  if (!selected) {
    return;
  }
  // The retry's answer, where "Restart and Retry" ran one: it is what is shown.
  let retryResult: unknown;
  try {
    const result = await activeClient.runProviderSetupAction(selected);
    if (isStaleCodexMcpSetupResult(selected, result)) {
      const choice = await vscode.window.showWarningMessage(
        "The OpenPhysics engine appears to be running old code and wrote the legacy Codex MCP routing format. Restart the engine and retry this setup action.",
        "Restart and Retry",
        "Dismiss"
      );
      if (choice === "Restart and Retry") {
        const restarted = await startFreshDaemon();
        if (restarted) {
          const retryClient = await getClient();
          retryResult = await retryClient?.runProviderSetupAction(selected);
          if (isStaleCodexMcpSetupResult(selected, retryResult)) {
            vscode.window.showErrorMessage("Codex MCP routing still used the legacy format after engine restart. Check the OpenPhysics output log.");
          }
        }
      }
    }
    showSetupResult(setupResultToShow(result, retryResult), line => output?.appendLine(line));
    try {
      await refreshAfterHostMutation();
    } catch {
      // The action answered and its result is on screen; a refresh that fails
      // does not make the action a failure.
    }
  } catch (error) {
    vscode.window.showErrorMessage(notificationText(`Provider setup action failed: ${formatError(error)}`));
    // An action can write some of its files before it raises, so the host
    // state is read again as after one that answered.
    try {
      await refreshAfterHostMutation();
    } catch {
      // The failure is already on screen; a refresh that fails too adds nothing to it.
    }
  }
}

function isStaleCodexMcpSetupResult(actionId: string, result: unknown): boolean {
  // Accept the qualified id (`codex.fix_mcp_routing`, per the
  // daemon-api-contract setup-action shape) and the legacy bare form.
  if (actionId !== "fix_mcp_routing" && actionId !== "codex.fix_mcp_routing") {
    return false;
  }
  if (!isRecord(result)) {
    return true;
  }
  const metadata = result.metadata;
  if (!isRecord(metadata)) {
    return true;
  }
  return typeof metadata.command !== "string" || !Array.isArray(metadata.args);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function workspaceRootPath(): string | undefined {
  return vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
}

function isOpenPhysicsProject(rootPath: string): boolean {
  try {
    return fs.statSync(path.join(rootPath, ".openphysics")).isDirectory();
  } catch {
    return false;
  }
}

// A workspace whose Step-1 init ran (`.openphysics/` exists) but whose Step-2
// commit never landed is flagged here. The wizard host sets it on Step-1 success
// and clears it on Step-2 commit; activation reads it to show a "finish setup"
// welcome, and the side panel (which owns the key) to offer that same resume
// row whenever a row of its own has suppressed the welcome.
//
// It lives in `workspaceState` — the extension host's per-workspace memento,
// which VSCode persists across reloads (the one requirement: a reload mid-wizard
// must still resume on Step 2). `.openphysics/` is daemon-owned, while the daemon
// knows nothing about this flag. Purely an editor concern: the shared
// backend init path that headless callers also drive is unaffected.
function isSetupIncomplete(): boolean {
  return extensionContext?.workspaceState.get<boolean>(SETUP_INCOMPLETE_KEY) === true;
}

function markSetupIncomplete(incomplete: boolean): void {
  void extensionContext?.workspaceState.update(
    SETUP_INCOMPLETE_KEY,
    incomplete ? true : undefined
  );
  // The same fact decides which step a revived wizard reopens on: Step 1
  // landing is what puts the user on Step 2, and finishing is what leaves no
  // step to resume.
  rememberRevivalSubject(WizardPanel.viewType, incomplete ? 2 : undefined);
}

/** This extension's own version — the frontend half of the version pair a
 *  daemon run is stamped with. */
function frontendVersion(): string | undefined {
  const declared = extensionContext?.extension.packageJSON.version;
  return typeof declared === "string" && declared ? declared : undefined;
}

function readLayoutRuntimeConfig(): LayoutRuntimeConfig {
  return {
    node_executable: process.execPath,
    electron: Boolean(process.versions.electron),
    idle_timeout_minutes: vscode.workspace.getConfiguration("openphysics.layout")
      .get<number>("wasmIdleTimeoutMinutes", 180),
  };
}

async function registerLayoutRuntime(): Promise<void> {
  const client = daemonClient.client;
  if (!client || authoringMode === "authoring") return;
  try {
    await layoutRuntimeRegistration.ensure(client, readLayoutRuntimeConfig());
  } catch (error) {
    output?.appendLine(`Graph layout runtime registration failed: ${formatError(error)}`);
  }
}

async function retryNativeLayoutBackend(): Promise<void> {
  const client = await getClient();
  if (!client || authoringMode === "authoring") {
    void vscode.window.showInformationMessage("Open a connected OpenPhysics research project to retry native graph layout.");
    return;
  }
  try {
    await layoutRuntimeRegistration.ensure(client, readLayoutRuntimeConfig(), true);
    void vscode.window.showInformationMessage("Native graph layout will be checked again before the next solve.");
  } catch (error) {
    void vscode.window.showErrorMessage(`Could not reset graph layout selection: ${formatError(error)}`);
  }
}

function readDaemonConfig(): DaemonConfig & { heartbeatIntervalMs: number } {
  const config = vscode.workspace.getConfiguration("openphysics.daemon");
  // Explicit pythonPath (dev override) wins; otherwise derive the interpreter
  // from the provisioned backend home (the pointer of record).
  const pythonPath = extensionContext
    ? resolveDaemonPythonPath(extensionContext, config.get<string>("pythonPath") || "")
    : config.get<string>("pythonPath") || "";
  return {
    urlOverride: readMachineScopedUrlOverride(
      config.inspect<string>("urlOverride")
    ),
    pythonPath,
    startupTimeoutMs: config.get<number>("startupTimeoutMs") || 30000,
    heartbeatIntervalMs: config.get<number>("heartbeatIntervalMs") || 30000,
    idleTimeoutSeconds: config.get<number>("idleTimeoutSeconds") || 900
  };
}

function renderStatus(): void {
  dashboardPanel?.publishEngineState();
  const snapshot = state?.snapshot();
  void vscode.commands.executeCommand("setContext", "openphysics.cartographyEnabled", cartographyEnabled(snapshot));
  if (engineStopping) {
    // Plain, no warning background: a stop the user asked for is in progress,
    // not a fault.
    updateStatus("OpenPhysics: stopping engine…");
    return;
  }
  if (!snapshot?.connected) {
    updateStatus("OpenPhysics: disconnected");
    return;
  }
  if (snapshot.health?.initialized === false) {
    updateStatus("OpenPhysics: initialize project");
    return;
  }
  // A blocking readiness row (e.g. MCP routing pointed at another project) means
  // agent work is landing somewhere wrong, so it outranks the graph counts and
  // carries the warning background. The dashboard inbox raises the same signal.
  // The click opens the Readiness list, whose blocking checks come first.
  if (snapshot.readinessOverall === "blocking") {
    const blocker = snapshot.readiness.find(check => check.status === "blocking");
    updateStatus(
      `$(warning) OpenPhysics: ${blocker?.label ?? "setup"} needs attention`,
      new vscode.ThemeColor("statusBarItem.warningBackground"),
      readinessStatusClick()
    );
    return;
  }
  // Connected, initialized and nothing blocking: the click opens the dashboard.
  const counts = snapshot.graphCounts;
  updateStatus(
    !counts ? "OpenPhysics: connected" : `OpenPhysics: ${counts.nodes} nodes, ${counts.edges} edges`,
    undefined,
    DASHBOARD_STATUS_CLICK
  );
}

/** The status item's click while a readiness check blocks: the Settings
 *  panel's Readiness group. */
function readinessStatusClick(): vscode.Command {
  return {
    command: "openphysics.openSettings",
    title: "OpenPhysics: Open Settings",
    arguments: [readinessFocus()],
  };
}

/** The status item's click while the engine is connected, the project
 *  initialized and nothing blocks. */
const DASHBOARD_STATUS_CLICK = "openphysics.openDashboard";

/** Write the status item. Every write sets its text, its background and its
 *  click: an omitted background clears a previous warning, and an omitted
 *  click is Refresh, which reconnects or starts the engine where there is
 *  none. */
function updateStatus(
  text: string,
  background?: vscode.ThemeColor,
  click?: string | vscode.Command
): void {
  if (statusBar) {
    statusBar.text = text;
    statusBar.backgroundColor = background;
    statusBar.command = click ?? "openphysics.refresh";
  }
}

function clearHeartbeat(): void {
  if (heartbeat) {
    clearInterval(heartbeat);
    heartbeat = undefined;
  }
}

function startEvents(activeClient: BackendClient): void {
  const registry = ensureEventRegistry();
  daemonClient.startEvents(
    activeClient,
    (event, data) => registry.dispatch(event, data),
    error => {
      output?.appendLine(`OpenPhysics event stream stopped: ${formatError(error)}`);
    },
  );
}

function ensureEventRegistry(): TypedEventRegistry {
  if (!eventRegistry) {
    eventRegistry = new TypedEventRegistry();
    // Each typed channel triggers the panels that depend on it; the
    // GraphPanel, cluster panel, dashboard, and other typed-subscription
    // panels register their own handlers via
    // OpenPhysicsWebviewPanel.attachSubscriptions.
    //
    // The shell handles three things here: (a) the catch-all
    // ``state_changed`` channel, which schedules the ambient refresh: the
    // whole `refresh()`, whose fan-out in `doRefresh` re-reads the graph
    // viewer, the node inspector and the other panels it lists, so a write
    // that moves no channel those two subscribe to (a Critic round's
    // closing moves `briefs` alone) still reaches them; (b) per-event
    // refresh of legacy panels (project guidance, sessions diff, node
    // inspector) which have not yet been migrated to attachSubscriptions,
    // and (c) the
    // skill catalog + wizard draft side-effects that do not own a panel.
    eventRegistry.subscribe("state_changed", () => eventPolicy?.stateChanged());
    eventRegistry.subscribe("settings_changed", () => eventPolicy?.settingsChanged());
    eventRegistry.subscribe("nodes_changed", () => {
      nodeInspectorPanel?.invalidateReferences();
      void nodeInspectorPanel?.refresh().catch(() => undefined);
      // Accepting a proposal writes the subject and wipes the row; a node write
      // from anywhere can also make a standing proposal stale.
      void proposalPanel?.refresh().catch(() => undefined);
    });
    eventRegistry.subscribe("changes_changed", () => {
      // The audit view is the change-log's full counterpart; refetch its window
      // when the change-log or an attribution pass bumps the channel.
      void auditPanel?.refresh().catch(() => undefined);
    });
    eventRegistry.subscribe("skill_library_reloaded", () =>
      eventPolicy?.skillLibraryReloaded());
    eventRegistry.subscribe("targets_changed", () => {
      void wizardPanel?.onEntitiesChanged();
    });
    eventRegistry.subscribe("guidance_changed", () => {
      void wizardPanel?.onEntitiesChanged();
      void projectGuidancePanel?.refresh().catch(() => undefined);
    });
  }
  return eventRegistry;
}

/**
 * The refresh behind ambient ``state_changed`` ticks, 350 ms on: the whole
 * `refresh()`, which re-reads the connection state, the tree view and the
 * status bar, and fans out in `doRefresh` to the panels it lists, the graph
 * viewer and the node inspector among them.
 */
function scheduleAmbientRefresh(): void {
  clearRefreshTimer();
  refreshTimer = setTimeout(() => {
    refreshTimer = undefined;
    // An ambient tick is graph/DB/config mtime movement — agent traffic, which
    // is most of a working session. None of it can change host readiness, and
    // the events that can (`settings_changed`, `skill_library_reloaded`)
    // invalidate the composite themselves. So this refresh owns no host-state
    // schedule: it takes the same lifecycle suppression the wizard's own
    // lifecycle-driving refreshes take, and deliberately schedules nothing of
    // its own afterwards. The suppression spans the coalesced drain, so an
    // explicit refresh that joins this one gets its host state from a panel's
    // `ensureHostState()` or the completion window's expiry instead.
    void (eventPolicy
      ? eventPolicy.runWithLifecycleHostScheduleSuppressed(refresh)
      : refresh());
  }, 350);
}

function clearRefreshTimer(): void {
  if (refreshTimer) {
    clearTimeout(refreshTimer);
    refreshTimer = undefined;
  }
}

let languageProvidersRegistered = false;

function registerLanguageProviders(
  catalog: AuthoringCatalog,
  apiClient: BackendClient,
  workspaceRoot: string,
): void {
  if (languageProvidersRegistered) {
    return;
  }
  languageProvidersRegistered = true;
  globalDisposables.push(
    registerSkillSourceCompletion(catalog),
    registerSkillSourceHover(catalog, apiClient),
    registerSkillSourceDefinition(catalog, workspaceRoot),
    registerSkillSourceSemanticTokens(),
  );
  if (editorSkillDiagnosticCollection) {
    globalDisposables.push(
      registerSkillSourceDiagnostics(
        editorSkillDiagnosticCollection,
        catalog,
        workspaceRoot,
        line => output?.appendLine(line),
      ),
    );
  }
}

const globalDisposables: vscode.Disposable[] = [];

function updateAuthoringStatusBar(): void {
  if (!authoringStatusBar || !authoringCatalog) {
    return;
  }
  const status = authoringCatalog.status;
  if (status === "unreachable") {
    authoringStatusBar.text = "$(warning) OpenPhysics: catalog stale";
    authoringStatusBar.tooltip = "Catalog refresh failed; completion uses last known data.";
    return;
  }
  authoringStatusBar.text = `$(book) OpenPhysics: authoring (rev ${authoringCatalog.revision})`;
  authoringStatusBar.tooltip = "OpenPhysics authoring catalog is fresh.";
}
