import * as vscode from "vscode";

/**
 * One panel VS Code may hand back after the editor outlived the extension host
 * that opened it — an extension update or `Developer: Restart Extension Host`,
 * and a window reload.
 */
export interface RevivablePanel {
  viewType: string;
  /**
   * Re-open onto the revived editor. `false` means there is nothing to revive
   * into — the workspace is not a project, or the panel needs an engine
   * connection it cannot get — and the editor is closed rather than left as a
   * webview no extension is listening to.
   */
  revive: (panel: vscode.WebviewPanel) => Promise<boolean>;
  /**
   * Reopen in `viewColumn` after the editor there was closed as an orphan of a
   * previous host. `false` means the same as for `revive`: nothing to reopen
   * into, and the orphan stays closed.
   */
  reopen: (viewColumn: vscode.ViewColumn) => Promise<boolean>;
}

export interface PanelRevivalDeps {
  /**
   * Settles when activation has finished building the panels. VS Code offers a
   * revived editor as soon as the serializer registers, which is earlier than
   * the panels exist, so every revival waits on this before asking for one.
   */
  activated: () => Promise<void>;
  registerSerializer: (
    viewType: string,
    serializer: vscode.WebviewPanelSerializer,
  ) => vscode.Disposable;
  reportError: (viewType: string, error: unknown) => void;
}

/**
 * Register a serializer per view type.
 *
 * Registration is what makes an OpenPhysics editor restorable at all: VS Code
 * keeps the editor either way, but with no serializer nothing ever re-attaches
 * to it, so its webview keeps a stale DOM, reports the engine unreachable once
 * its own liveness timer lapses, and posts every button press into a disposed
 * bridge.
 */
export function registerPanelRevival(
  panels: RevivablePanel[],
  deps: PanelRevivalDeps,
): vscode.Disposable[] {
  return panels.map((entry) =>
    deps.registerSerializer(entry.viewType, {
      deserializeWebviewPanel: async (panel: vscode.WebviewPanel) => {
        pendingRevivals.set(entry.viewType, (pendingRevivals.get(entry.viewType) ?? 0) + 1);
        try {
          await deps.activated();
          try {
            if (await entry.revive(panel)) {
              return;
            }
          } catch (error) {
            deps.reportError(entry.viewType, error);
          }
          panel.dispose();
        } finally {
          pendingRevivals.set(entry.viewType, (pendingRevivals.get(entry.viewType) ?? 1) - 1);
        }
      },
    }),
  );
}

/** Revivals VS Code has handed over that have not finished, by view type. */
const pendingRevivals = new Map<string, number>();

/** How many editors of `viewType` a serializer is in the middle of reviving. */
export function pendingRevivalCount(viewType: string): number {
  return pendingRevivals.get(viewType) ?? 0;
}

/**
 * Whether this activation follows a host-only restart of the same window.
 *
 * `vscode.env.sessionId` belongs to the window: a reload issues a new one, a
 * restart of the extension host alone keeps it. The previous activation's id
 * rides workspace state, so the first activation in a window compares against
 * nothing and is never mistaken for a restart.
 */
export function isHostOnlyRestart(
  previousSessionId: string | undefined,
  currentSessionId: string,
): boolean {
  return previousSessionId !== undefined && previousSessionId === currentSessionId;
}

/** VS Code reports an extension webview's tab under its view type with this prefix. */
const WEBVIEW_TAB_VIEW_TYPE_PREFIX = "mainThreadWebview-";

export interface OrphanedPanelTab {
  /** The panel's own view type, prefix removed. */
  viewType: string;
  viewColumn: vscode.ViewColumn;
  isActive: boolean;
  tab: vscode.Tab;
}

/**
 * The open editors whose view type one of `viewTypes` owns. After a host-only
 * restart every one of them is an orphan: this host created none of them and
 * VS Code will hand none of them over.
 */
export function orphanedPanelTabs(
  groups: readonly vscode.TabGroup[],
  viewTypes: ReadonlySet<string>,
): OrphanedPanelTab[] {
  const found: OrphanedPanelTab[] = [];
  for (const group of groups) {
    for (const tab of group.tabs) {
      if (!(tab.input instanceof vscode.TabInputWebview)) {
        continue;
      }
      const viewType = tab.input.viewType.startsWith(WEBVIEW_TAB_VIEW_TYPE_PREFIX)
        ? tab.input.viewType.slice(WEBVIEW_TAB_VIEW_TYPE_PREFIX.length)
        : tab.input.viewType;
      if (viewTypes.has(viewType)) {
        found.push({ viewType, viewColumn: group.viewColumn, isActive: tab.isActive, tab });
      }
    }
  }
  return found;
}

export interface PanelSweepDeps {
  tabGroups: () => readonly vscode.TabGroup[];
  closeTab: (tab: vscode.Tab) => Thenable<boolean>;
  reportError: (viewType: string, error: unknown) => void;
}

/**
 * Close the editors the previous extension host left behind and reopen each
 * through its panel's own open path, in the column it occupied.
 *
 * Runs only after a host-only restart (`isHostOnlyRestart`), when the
 * serializer path has nothing to do. An editor a serializer is nonetheless
 * reviving is left to it. Within a group the orphan that was active reopens
 * last, so it is active again afterwards. Returns the view types reopened.
 */
export async function sweepOrphanedPanels(
  panels: RevivablePanel[],
  deps: PanelSweepDeps,
): Promise<string[]> {
  const byViewType = new Map(panels.map((entry) => [entry.viewType, entry]));
  const orphans = orphanedPanelTabs(deps.tabGroups(), new Set(byViewType.keys()))
    .filter((orphan) => pendingRevivalCount(orphan.viewType) === 0)
    .sort((a, b) => Number(a.isActive) - Number(b.isActive));
  const reopened: string[] = [];
  for (const orphan of orphans) {
    await deps.closeTab(orphan.tab);
    try {
      if (await byViewType.get(orphan.viewType)!.reopen(orphan.viewColumn)) {
        reopened.push(orphan.viewType);
      }
    } catch (error) {
      deps.reportError(orphan.viewType, error);
    }
  }
  return reopened;
}
