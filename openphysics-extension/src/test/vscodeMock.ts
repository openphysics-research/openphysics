/**
 * Minimal `vscode` test double for exercising the editor-coupled extension code
 * (backendSetup / treeView / dashboardPanel) under `node --test`, which has no
 * `vscode` module at runtime. Importing this module installs a `Module._load`
 * hook so `require("vscode")` resolves to the double below; it must be imported
 * *before* any module under test that imports `vscode`.
 *
 * Only the surface those files touch is implemented — window dialogs/inputs/progress,
 * workspace configuration, commands (`setContext` captured), the clipboard
 * (writes captured), an OutputChannel, and just enough of the
 * TreeItem/EventEmitter/ThemeIcon/Uri classes and the enums to load and drive them. Tests queue dialog return values in `responses`
 * and read `recorded` / `contextKeys` / `configStore` back.
 */
import Module from "node:module";

type AnyArgs = unknown[];

export const recorded = {
  showInformationMessage: [] as AnyArgs[],
  showWarningMessage: [] as AnyArgs[],
  showErrorMessage: [] as AnyArgs[],
  showOpenDialog: [] as AnyArgs[],
  showInputBox: [] as AnyArgs[],
  showQuickPick: [] as AnyArgs[],
  executeCommand: [] as AnyArgs[],
  configUpdates: [] as Array<{ section: string; key: string; value: unknown; target: unknown }>,
  outputLines: [] as string[],
  statusBarMessages: [] as Array<[string, number]>,
  clipboardWrites: [] as string[],
  openExternal: [] as string[],
  posted: [] as unknown[],
  webviewPanels: [] as ReturnType<typeof makeWebviewPanel>[],
  /** `createWebviewPanel` arguments, in call order: viewType, title, showOptions, options. */
  webviewPanelArgs: [] as AnyArgs[],
  /** Tabs handed to `window.tabGroups.close`, in call order. */
  closedTabs: [] as unknown[],
};

/** `window.tabGroups.all`, settable by a test that stages open editors. */
export const tabGroups = { all: [] as unknown[] };

/** FIFO return values a test queues before driving code that opens a dialog. */
export const responses = {
  showInformationMessage: [] as unknown[],
  showWarningMessage: [] as unknown[],
  showErrorMessage: [] as unknown[],
  showOpenDialog: [] as unknown[],
  showInputBox: [] as unknown[],
  showQuickPick: [] as unknown[],
  /** `openExternal` results, in call order. A queued `Error` is thrown rather
   *  than returned; anything else is coerced to the boolean the real API
   *  resolves. Empty queue → the success default. */
  openExternal: [] as unknown[],
  executeCommand: [] as unknown[],
};

/** Extension ids `extensions.getExtension` reports as installed. A deep link
 *  into another extension is only offered when its owner is here to take it. */
export const installedExtensions = new Set<string>();
/** Manifests visible to editor-contribution discovery in the current host. */
export const extensionManifests: Array<{ id: string; packageJSON: unknown; isActive?: boolean }> = [];
/** `setContext` writes, keyed by context key (welcome-view gating). */
export const contextKeys = new Map<string, unknown>();
/** In-memory configuration, keyed `section` → `key` → value. */
export const configStore = new Map<string, Map<string, unknown>>();

function sectionMap(section: string): Map<string, unknown> {
  let map = configStore.get(section);
  if (!map) {
    map = new Map();
    configStore.set(section, map);
  }
  return map;
}

export function resetVscodeMock(): void {
  for (const list of Object.values(recorded)) {
    (list as unknown[]).length = 0;
  }
  for (const list of Object.values(responses)) {
    list.length = 0;
  }
  contextKeys.clear();
  configStore.clear();
  installedExtensions.clear();
  extensionManifests.length = 0;
  tabGroups.all = [];
  vscodeMock.env.sessionId = "session-1";
}

class ThemeIcon {
  constructor(public readonly id: string) {}
}

class EventEmitter<T> {
  private listeners: Array<(e: T) => void> = [];
  event = (listener: (e: T) => void): { dispose(): void } => {
    this.listeners.push(listener);
    return { dispose: () => undefined };
  };
  fire(data: T): void {
    for (const listener of this.listeners) {
      listener(data);
    }
  }
  dispose(): void {
    this.listeners = [];
  }
}

/** The tab input VS Code reports for an extension webview editor. */
class TabInputWebview {
  constructor(public readonly viewType: string) {}
}

class TabInputText {
  constructor(public readonly uri: Uri) {}
}

class TabInputCustom {
  constructor(public readonly uri: Uri, public readonly viewType: string) {}
}

class TreeItem {
  label: unknown;
  collapsibleState: unknown;
  iconPath?: unknown;
  tooltip?: unknown;
  description?: unknown;
  contextValue?: string;
  command?: unknown;
  constructor(label: unknown, collapsibleState?: unknown) {
    this.label = label;
    this.collapsibleState = collapsibleState;
  }
}

class Uri {
  private constructor(public readonly fsPath: string) {}
  static file(p: string): Uri {
    return new Uri(p);
  }
  static joinPath(base: Uri, ...segments: string[]): Uri {
    return new Uri([base.fsPath, ...segments].join("/"));
  }
  /** Enough for the deep links the extension hands to `env.openExternal`: the
   *  value round-trips through `toString()`, which is what the double records. */
  static parse(value: string): Uri {
    return new Uri(value);
  }
  toString(): string {
    return this.fsPath;
  }
  get path(): string {
    return this.fsPath;
  }
}

function outputChannel(): Record<string, unknown> {
  return {
    appendLine: (line: string) => recorded.outputLines.push(line),
    append: (text: string) => recorded.outputLines.push(text),
    show: () => undefined,
    clear: () => undefined,
    dispose: () => undefined,
    name: "OpenPhysics",
  };
}

function shiftOr<T>(queue: T[], fallback: T): T {
  return queue.length ? (queue.shift() as T) : fallback;
}

/** A webview-panel double sufficient for OpenPhysicsWebviewPanel: it captures
 *  posted messages and lets a test push inbound messages (e.g. the ready
 *  handshake) via `__receive`. */
export function makeWebviewPanel(): any {
  let messageHandler: ((m: unknown) => void) | undefined;
  const disposeHandlers: Array<() => void> = [];
  const posts: unknown[] = [];
  const webview = {
    _html: "",
    cspSource: "vscode-webview://mock",
    asWebviewUri: (uri: Uri) => uri,
    onDidReceiveMessage: (handler: (m: unknown) => void) => {
      messageHandler = handler;
      return { dispose: () => undefined };
    },
    postMessage: (m: unknown) => {
      posts.push(structuredClone(m));
      recorded.posted.push(m);
      return Promise.resolve(true);
    },
    get html() {
      return this._html;
    },
    set html(value: string) {
      this._html = value;
    },
  };
  const panel = {
    webview,
    // Revival hands a panel back already on screen; counting reveals is how a
    // test tells "reopened it" from "yanked the user's focus to it".
    __posts: posts,
    __reveals: 0,
    __disposed: false,
    reveal: () => {
      panel.__reveals += 1;
    },
    dispose: () => {
      panel.__disposed = true;
      for (const h of disposeHandlers) {
        h();
      }
    },
    onDidDispose: (handler: () => void) => {
      disposeHandlers.push(handler);
      return { dispose: () => undefined };
    },
    set title(_t: string) {
      /* ignore */
    },
    __receive: (m: unknown) => messageHandler?.(m),
  };
  return panel;
}

const vscodeMock = {
  window: {
    showInformationMessage: (...args: AnyArgs) => {
      recorded.showInformationMessage.push(args);
      return Promise.resolve(shiftOr(responses.showInformationMessage, undefined));
    },
    showWarningMessage: (...args: AnyArgs) => {
      recorded.showWarningMessage.push(args);
      return Promise.resolve(shiftOr(responses.showWarningMessage, undefined));
    },
    showErrorMessage: (...args: AnyArgs) => {
      recorded.showErrorMessage.push(args);
      return Promise.resolve(shiftOr(responses.showErrorMessage, undefined));
    },
    showOpenDialog: (...args: AnyArgs) => {
      recorded.showOpenDialog.push(args);
      return Promise.resolve(shiftOr(responses.showOpenDialog, undefined));
    },
    showInputBox: (...args: AnyArgs) => {
      recorded.showInputBox.push(args);
      return Promise.resolve(shiftOr(responses.showInputBox, undefined));
    },
    showQuickPick: (...args: AnyArgs) => {
      recorded.showQuickPick.push(args);
      return Promise.resolve(shiftOr(responses.showQuickPick, undefined));
    },
    withProgress: (_options: unknown, task: (progress: unknown, token: unknown) => unknown) =>
      Promise.resolve(
        task(
          { report: () => undefined },
          { isCancellationRequested: false, onCancellationRequested: () => ({ dispose: () => undefined }) }
        )
      ),
    createOutputChannel: () => outputChannel(),
    setStatusBarMessage: (message: string, timeout: number) => { recorded.statusBarMessages.push([message, timeout]); return {dispose() {}}; },
    createWebviewPanel: (...args: AnyArgs) => {
      recorded.webviewPanelArgs.push(args);
      const panel = makeWebviewPanel();
      recorded.webviewPanels.push(panel);
      return panel;
    },
    tabGroups: {
      get all() {
        return tabGroups.all;
      },
      get activeTabGroup() {
        const groups = tabGroups.all as Array<{ isActive?: boolean; tabs: Array<{ isActive?: boolean }> }>;
        const group = groups.find((group) => group.isActive) ?? groups.at(-1);
        return { ...group, activeTab: group?.tabs.find((tab) => tab.isActive) };
      },
      close: (tab: unknown) => {
        recorded.closedTabs.push(tab);
        return Promise.resolve(true);
      },
    },
  },
  workspace: {
    getConfiguration: (section: string) => ({
      get: (key: string, dflt?: unknown) => {
        const map = sectionMap(section);
        return map.has(key) ? map.get(key) : dflt;
      },
      update: (key: string, value: unknown, target: unknown) => {
        sectionMap(section).set(key, value);
        recorded.configUpdates.push({ section, key, value, target });
        return Promise.resolve();
      },
    }),
    workspaceFolders: undefined as unknown,
    asRelativePath: (p: string) => p,
    getWorkspaceFolder: () => undefined,
  },
  commands: {
    executeCommand: (command: string, ...args: AnyArgs) => {
      recorded.executeCommand.push([command, ...args]);
      if (command === "setContext") {
        contextKeys.set(String(args[0]), args[1]);
      }
      const next = responses.executeCommand.shift();
      if (next instanceof Error) return Promise.reject(next);
      if (typeof next === "function") return Promise.resolve(next(command, ...args));
      return Promise.resolve(undefined);
    },
  },
  extensions: {
    get all() { return extensionManifests; },
    getExtension: (id: string) =>
      installedExtensions.has(id) ? { id, isActive: true } : undefined,
  },
  env: {
    sessionId: "session-1",
    clipboard: {
      writeText: (text: string) => {
        recorded.clipboardWrites.push(text);
        return Promise.resolve();
      },
    },
    openExternal: (uri: { fsPath?: string; toString(): string }) => {
      recorded.openExternal.push(uri.fsPath ?? uri.toString());
      const next = shiftOr<unknown>(responses.openExternal, true);
      return next instanceof Error ? Promise.reject(next) : Promise.resolve(Boolean(next));
    },
  },
  ConfigurationTarget: { Global: 1, Workspace: 2, WorkspaceFolder: 3 },
  ProgressLocation: { SourceControl: 1, Window: 10, Notification: 15 },
  ExtensionMode: { Production: 1, Development: 2, Test: 3 },
  ViewColumn: { Active: -1, Beside: -2, One: 1, Two: 2 },
  TreeItemCollapsibleState: { None: 0, Collapsed: 1, Expanded: 2 },
  ThemeIcon,
  EventEmitter,
  TreeItem,
  TabInputWebview,
  TabInputText,
  TabInputCustom,
  Uri,
};

// Install the require hook once (idempotent across test files in one process).
const loader = Module as unknown as { _load: (...a: unknown[]) => unknown };
const original = loader._load;
if (!(original as { __openphysicsPatched?: boolean }).__openphysicsPatched) {
  const patched = function (this: unknown, ...args: unknown[]) {
    if (args[0] === "vscode") {
      return vscodeMock;
    }
    return original.apply(this, args);
  };
  (patched as { __openphysicsPatched?: boolean }).__openphysicsPatched = true;
  loader._load = patched;
}

export { vscodeMock };
