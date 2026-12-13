/**
 * Shared fixtures for the vscode-coupled backend/tree/dashboard tests: a mock
 * ExtensionContext and on-disk bundled-payload / installed-backend layouts that
 * drive `detect()` to a chosen status without running a real provision.
 *
 * `tmpDir` is the extension suite's one scratch-directory source: it hands out
 * directories inside a per-process root that goes away when the process exits,
 * so a run leaves nothing in the system temp dir.
 *
 * Not a test file (no `.test` suffix) — imported by the behavioral suites.
 */
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import type * as vscode from "vscode";
import type { ProvisionStep } from "../bootstrap/journal";
import type { UpdateNotice } from "../bootstrap/manifest";

/** Prefix of the per-run root every scratch dir below is created inside. The
 *  pid is part of the name so a later run can tell a live root from a stale
 *  one. */
const RUN_ROOT_PREFIX = "op-ext-run-";

/** What a sweep at the top of a run reclaims: this scheme's own roots from
 *  runs that died before their exit hook could fire, and the prefixes the
 *  suite used to create directly in the temp dir. Every prefix below is
 *  claimed by the extension test suite, so a top-level match is always debris
 *  — the live directories of a run live one level down, inside its run root. */
const STALE_ROOT_PREFIXES = [
  RUN_ROOT_PREFIX,
  "op-ext-",
  "op-gesture-probe-",
  "op-backend-",
  "op-bare-",
  "op-journal-",
  "op-lock-",
  "op-manifest-",
  "op-next-",
  "op-notice-",
  "op-retire-next-",
  "op-syspath-",
  "openphysics-extension-test-",
  "openphysics-extension-core-test-",
  "openphysics-mode-",
];

function isRunning(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    // EPERM means the pid exists and belongs to someone else.
    return (err as NodeJS.ErrnoException).code === "EPERM";
  }
}

/** Remove every scratch root of a run that is no longer alive. A root whose
 *  pid is still running is left untouched: a sibling test process owns it. */
function sweepStaleRoots(): void {
  let entries: string[];
  try {
    entries = fs.readdirSync(os.tmpdir());
  } catch {
    return;
  }
  for (const entry of entries) {
    const prefix = STALE_ROOT_PREFIXES.find((p) => entry.startsWith(p));
    if (prefix === undefined) {
      continue;
    }
    if (prefix === RUN_ROOT_PREFIX) {
      const pid = Number.parseInt(entry.slice(prefix.length).split("-")[0], 10);
      if (Number.isFinite(pid) && isRunning(pid)) {
        continue;
      }
    }
    fs.rmSync(path.join(os.tmpdir(), entry), { recursive: true, force: true });
  }
}

let runRoot: string | undefined;

/** The scratch root for this test process, created on first use and removed
 *  when the process exits. */
function ensureRunRoot(): string {
  if (runRoot === undefined) {
    sweepStaleRoots();
    runRoot = fs.mkdtempSync(path.join(os.tmpdir(), `${RUN_ROOT_PREFIX}${process.pid}-`));
    const root = runRoot;
    process.on("exit", () => fs.rmSync(root, { recursive: true, force: true }));
  }
  return runRoot;
}

/** A scratch directory for one test, inside this process's run root. */
export function tmpDir(prefix = "op-ext-"): string {
  return fs.mkdtempSync(path.join(ensureRunRoot(), prefix));
}

/** The run root, for the fixture's own leak coverage. */
export function currentRunRoot(): string {
  return ensureRunRoot();
}

/** An in-memory `Memento`, for the workspace-scoped UI state (the update
 *  takeover dismissal). */
export function makeMemento(): vscode.Memento {
  const store = new Map<string, unknown>();
  return {
    keys: () => [...store.keys()],
    get: (key: string, dflt?: unknown) => (store.has(key) ? store.get(key) : dflt),
    update: (key: string, value: unknown) => {
      store.set(key, value);
      return Promise.resolve();
    },
  } as unknown as vscode.Memento;
}

/** The slice of ExtensionContext the backend code reads. */
export function makeContext(extensionRoot: string): vscode.ExtensionContext {
  return {
    extensionUri: { fsPath: extensionRoot },
    workspaceState: makeMemento(),
    globalState: makeMemento(),
  } as unknown as vscode.ExtensionContext;
}

/** Write a minimal bundled payload (manifest + wheel + lock) at `version`, so
 *  `detect()` sees an installable/updatable backend for this extension. */
export function writeBundledPayload(
  extensionRoot: string,
  version: string,
  updateNotice?: UpdateNotice
): void {
  const bundled = path.join(extensionRoot, "bundled");
  fs.mkdirSync(bundled, { recursive: true });
  fs.writeFileSync(path.join(bundled, "openphysics.whl"), "wheel");
  fs.writeFileSync(path.join(bundled, "requirements.lock.txt"), "");
  const manifest: Record<string, unknown> = {
    version,
    wheel: "openphysics.whl",
    requirements_lock: "requirements.lock.txt",
    python_version: "3.12",
    // detect() only needs uvTriple(host) to resolve; the sha map content is a
    // provision-time trust root, irrelevant to detection.
    uv: { version: "0.99.0", min_version: "0.5.0", sha256: {} },
  };
  if (updateNotice) {
    manifest.update_notice = updateNotice;
  }
  fs.writeFileSync(path.join(bundled, "manifest.json"), JSON.stringify(manifest));
}

/** Fake an installed backend at `version` under `home` (journal + interpreter
 *  file) so `detect()` compares it against the bundled version. `inProgressStep`
 *  writes the journal an interrupted provision leaves behind. */
export function writeInstalledBackend(
  home: string,
  version: string,
  inProgressStep?: ProvisionStep
): void {
  fs.mkdirSync(home, { recursive: true });
  const journal: Record<string, unknown> = { wheel_version: version };
  if (inProgressStep) {
    journal.in_progress_step = inProgressStep;
  }
  fs.writeFileSync(path.join(home, "state.json"), JSON.stringify(journal));
  const binDir = path.join(home, "venv", "bin");
  fs.mkdirSync(binDir, { recursive: true });
  fs.writeFileSync(path.join(binDir, "python"), "#!/bin/sh\n");
}
