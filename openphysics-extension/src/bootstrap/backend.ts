import * as fs from "node:fs";
import * as path from "node:path";
import { randomUUID } from "node:crypto";
import {
  ChecksumMismatchError,
  downloadFile,
  extractArchive,
  findFileRecursive,
  verifySha256,
} from "./download";
import { acquireBootstrapLock } from "./lock";
import { readBundledPayload, type BundledPayload, type UpdateNotice } from "./manifest";
import { nativeLayoutProblem, stageNativeLayout } from "./nativeLayout";
import {
  backendLayout,
  hardwareArchitecture,
  nativeLayoutTarget,
  pythonRequest,
  resolveBackendHome,
  uvAssetName,
  uvDownloadUrl,
  uvTriple,
  venvPython,
  type BackendLayout,
  type PlatformLike,
} from "./paths";
import { readJournal, writeJournal, type BackendState, type ProvisionStep } from "./journal";
import {
  compareVersions,
  probeUvVersion,
  runCommand,
  runUv,
  runWithScanRetry,
  venvInstallEnv,
  type SpawnLike,
} from "./uvRunner";

/**
 * The machine-setup core. vscode-free by design: the extension wires UI
 * (consent, progress,
 * settings persistence) around `detect` + `provision` + `rollback` + `remove`.
 */

export type DetectStatus =
  | "healthy"
  | "fresh"
  | "incomplete"
  | "update"
  | "downgrade"
  | "unsupported"
  | "no-payload";

export interface DetectResult {
  status: DetectStatus;
  detail: string;
  home: string;
  bundledVersion?: string;
  installedVersion?: string;
  /** Release-authored notice for the incoming (bundled) version. */
  updateNotice?: UpdateNotice;
  /** The installed CPython is a foreign-architecture build running through the
   *  OS's translation layer. A reinstall is what swaps it for the native one. */
  translated?: boolean;
}

export interface BackendDeps {
  extensionRoot: string;
  host: PlatformLike;
  /** Custom install location (the `openphysics.backend.home` setting). */
  homeOverride?: string;
  fetchImpl?: typeof fetch;
  spawnImpl?: SpawnLike;
  log?: (line: string) => void;
  /** Progress callback per step (drives the withProgress UI). */
  report?: (step: ProvisionStep, detail: string) => void;
}

function layoutFor(deps: BackendDeps): BackendLayout {
  const home = deps.homeOverride?.trim()
    ? path.resolve(deps.homeOverride.trim())
    : resolveBackendHome(deps.host);
  return backendLayout(home, deps.host);
}

function layoutExecutionDirectory(layout: BackendLayout): string {
  return path.join(layout.cacheDir, "layout", "execution");
}

function enableLayout(layout: BackendLayout): void {
  fs.rmSync(path.join(layoutExecutionDirectory(layout), "disabled"), { force: true });
}

export function backendInterpreter(deps: BackendDeps): string {
  const layout = layoutFor(deps);
  return venvPython(layout.venvDir, deps.host);
}

/** Read-only, runs on every activation. */
export function detect(deps: BackendDeps): DetectResult {
  const layout = layoutFor(deps);
  let payload: BundledPayload;
  try {
    payload = readBundledPayload(deps.extensionRoot);
  } catch (error) {
    return { status: "no-payload", detail: (error as Error).message, home: layout.home };
  }
  const bundledVersion = payload.manifest.version;
  const updateNotice = payload.manifest.update_notice;
  if (!uvTriple(deps.host)) {
    // The hardware reading, not `process.arch`: what is unsupported is the
    // machine, and on a translated host the two disagree.
    return {
      status: "unsupported",
      detail: `unsupported platform/arch: ${deps.host.platform}/${hardwareArchitecture(deps.host) ?? deps.host.arch}`,
      home: layout.home,
      bundledVersion,
    };
  }
  if (
    payload.manifest.native_layout
    && payload.manifest.native_layout.target !== nativeLayoutTarget(deps.host)
    && !payload.manifest.wasm_layout
  ) {
    return {
      status: "unsupported",
      detail: `this extension bundles native layout for ${payload.manifest.native_layout.target}; this host requires ${nativeLayoutTarget(deps.host)}`,
      home: layout.home,
      bundledVersion,
    };
  }
  const journal = readJournal(layout.stateFile);
  const interpreter = venvPython(layout.venvDir, deps.host);
  if (journal?.in_progress_step) {
    return {
      status: "incomplete",
      detail: `setup was interrupted at step '${journal.in_progress_step}'`,
      home: layout.home,
      bundledVersion,
      installedVersion: journal.wheel_version,
    };
  }
  if (!journal?.wheel_version || !fs.existsSync(interpreter)) {
    return {
      status: "fresh",
      detail: !journal
        ? "no backend provisioned"
        : !fs.existsSync(interpreter)
          ? `backend home exists but the interpreter is missing (${interpreter})`
          : "backend present but its recorded version is missing; reinstall to repair",
      home: layout.home,
      bundledVersion,
    };
  }
  const translated = isTranslatedInstall(journal);
  const cmp = compareVersions(journal.wheel_version, bundledVersion);
  if (cmp < 0) {
    return {
      status: "update",
      detail: `backend ${journal.wheel_version} → ${bundledVersion}`,
      home: layout.home,
      bundledVersion,
      installedVersion: journal.wheel_version,
      updateNotice,
      translated,
    };
  }
  if (cmp > 0) {
    return {
      status: "downgrade",
      detail: `installed backend ${journal.wheel_version} is newer than this extension's ${bundledVersion}`,
      home: layout.home,
      bundledVersion,
      installedVersion: journal.wheel_version,
      updateNotice,
      translated,
    };
  }
  const nativeProblem = nativeLayoutProblem(payload, layout.venvDir, deps.host);
  if (nativeProblem) {
    return {
      status: "incomplete",
      detail: `${nativeProblem}; reinstall to repair`,
      home: layout.home,
      bundledVersion,
      installedVersion: journal.wheel_version,
      translated,
    };
  }
  return {
    status: "healthy",
    detail: `backend ${journal.wheel_version} at ${layout.home}`,
    home: layout.home,
    bundledVersion,
    installedVersion: journal.wheel_version,
    translated,
  };
}

/** The installed interpreter runs as one architecture on a machine that is
 *  another: a foreign build under the OS's translation layer. Both readings
 *  come from one selfcheck of the live environment, so a journal carrying
 *  neither says nothing either way. */
function isTranslatedInstall(journal: BackendState): boolean {
  const { python_machine: machine, hardware_architecture: hardware } = journal;
  return Boolean(machine && hardware && machine !== hardware);
}

/**
 * Record the installed interpreter's architecture in the journal, for an
 * install provisioned before the bootstrap recorded it.
 *
 * A selfcheck is a subprocess, so this is an activation-time job rather than
 * part of the read-only `detect`: it runs once, writes both readings, and
 * every later `detect` answers `translated` from the journal. Returns whether
 * the journal changed, so a caller can republish the backend state.
 */
export async function recordInstalledArchitecture(deps: BackendDeps): Promise<boolean> {
  const layout = layoutFor(deps);
  const journal = readJournal(layout.stateFile);
  if (
    !journal
    || !journal.wheel_version
    || journal.in_progress_step
    || (journal.python_machine && journal.hardware_architecture)
  ) {
    return false;
  }
  const interpreter = venvPython(layout.venvDir, deps.host);
  if (!fs.existsSync(interpreter)) {
    return false;
  }
  let report: SelfcheckReport | undefined;
  try {
    report = (await runSelfcheck(interpreter, layout, deps)).report;
  } catch {
    return false;
  }
  if (!report?.machine || !report.hardware) {
    return false;
  }
  const current = readJournal(layout.stateFile);
  if (!current) {
    return false;
  }
  current.python_machine = report.machine;
  current.hardware_architecture = report.hardware;
  writeJournal(layout.stateFile, current);
  return true;
}

interface SelfcheckReport {
  ok: boolean;
  version?: string;
  python?: string;
  /** The architecture the installed interpreter runs as. */
  machine?: string;
  /** The architecture of the machine it runs on. */
  hardware?: string;
  skill_source_provenance?: string;
  skill_blocks?: number;
  error?: string;
}

interface SelfcheckOutcome {
  report?: SelfcheckReport;
  code: number;
  stderr: string;
}

/**
 * Run the backend's `--selfcheck` against one interpreter. The interpreter is a
 * parameter because callers verify different environments: the staged venv
 * before a swap, and the live venv afterwards.
 */
async function runSelfcheck(
  python: string,
  layout: BackendLayout,
  deps: BackendDeps,
  signal?: AbortSignal
): Promise<SelfcheckOutcome> {
  const result = await runCommand(python, ["-P", "-m", "openphysics.daemon", "--selfcheck"], {
    cwd: layout.home,
    spawnImpl: deps.spawnImpl,
    timeoutMs: 120000,
    signal,
  });
  let report: SelfcheckReport | undefined;
  try {
    report = JSON.parse(result.stdout.trim().split(/\r?\n/).pop() ?? "") as SelfcheckReport;
  } catch {
    report = undefined;
  }
  return { report, code: result.code, stderr: result.stderr };
}

/**
 * Whether an already-installed environment is genuinely usable. Applies the
 * same provenance rule as the pre-swap verification: a venv serving
 * skill-source from outside the wheel is the corruption a forced reinstall
 * exists to repair, so it must not be mistaken for a healthy install.
 */
async function selfcheckPasses(
  python: string,
  layout: BackendLayout,
  deps: BackendDeps,
  signal?: AbortSignal
): Promise<boolean> {
  try {
    const outcome = await runSelfcheck(python, layout, deps, signal);
    return (
      outcome.code === 0
      && outcome.report?.ok === true
      && outcome.report.skill_source_provenance === "package"
    );
  } catch {
    return false;
  }
}

type RemoveTree = (target: string) => void;

function removeTree(target: string): void {
  fs.rmSync(target, { recursive: true, force: true, maxRetries: 1, retryDelay: 100 });
}

/**
 * Cleanup is garbage collection, never a prerequisite for provisioning.
 * In particular, Windows may keep a native module mapped through another
 * hard-link. Leave that retired environment for a later run instead of
 * making an otherwise-safe update fail.
 */
export function removeTreeBestEffort(
  target: string,
  log: (line: string) => void,
  remove: RemoveTree = removeTree
): boolean {
  try {
    remove(target);
    return true;
  } catch (error) {
    log(`[bootstrap] cleanup deferred for ${target}: ${(error as Error).message}`);
    return false;
  }
}

function isStagingArtifact(entry: string, stagingBase: string): boolean {
  return entry === stagingBase
    || entry.startsWith(`${stagingBase}-`)
    || entry.startsWith(`${stagingBase}.retired-`);
}

function cleanupEnvironmentArtifacts(
  layout: BackendLayout,
  log: (line: string) => void,
  options: { previousIsSuperseded: boolean }
): void {
  let entries: string[];
  try {
    entries = fs.readdirSync(layout.home);
  } catch (error) {
    log(`[bootstrap] cleanup scan deferred for ${layout.home}: ${(error as Error).message}`);
    return;
  }
  const stagingBase = path.basename(layout.stagingVenvDir);
  const previousBase = path.basename(layout.previousVenvDir);
  for (const entry of entries) {
    const staleStaging = isStagingArtifact(entry, stagingBase);
    const supersededPrevious = options.previousIsSuperseded
      && entry.startsWith(`${previousBase}.retired-`);
    const completedRollbackParking = options.previousIsSuperseded
      && entry.startsWith("venv.rollback-");
    if (staleStaging || supersededPrevious || completedRollbackParking) {
      removeTreeBestEffort(path.join(layout.home, entry), log);
    }
  }
}

async function retireEnvironment(
  directory: string,
  log: (line: string) => void
): Promise<string | undefined> {
  if (!fs.existsSync(directory)) {
    return undefined;
  }
  const retired = `${directory}.retired-${randomUUID()}`;
  await renameWithRetry(directory, retired);
  log(`[bootstrap] retired ${directory} as ${retired}`);
  return retired;
}

async function renameWithRetry(from: string, to: string, attempts = 5): Promise<void> {
  let lastError: unknown;
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    try {
      fs.renameSync(from, to);
      return;
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code !== "EPERM" && code !== "EBUSY" && code !== "EACCES" && code !== "ENOTEMPTY") {
        throw error;
      }
      lastError = error;
      await new Promise((r) => setTimeout(r, 400 * 2 ** attempt));
    }
  }
  throw new Error(
    `could not replace ${to} — an engine may still be running from it. `
      + `Close other OpenPhysics windows (engines self-stop after their idle timeout) and retry. (${String(lastError)})`
  );
}

/**
 * Provision (or re-provision) the backend. Idempotent and resumable: every
 * step re-validates, the venv is built in `venv.staging-*` and only swapped
 * live after `--selfcheck` passes, and the journal records progress so an
 * interrupted run continues instead of restarting. Each attempt uses a
 * unique staging directory; stale environments are garbage-collected only
 * when Windows permits it.
 */
export async function provision(
  deps: BackendDeps,
  options: { signal?: AbortSignal; force?: boolean } = {}
): Promise<BackendState> {
  const log = deps.log ?? (() => undefined);
  const report = deps.report ?? (() => undefined);
  const signal = options.signal;
  const payload = readBundledPayload(deps.extensionRoot);
  const manifest = payload.manifest;
  const layout = layoutFor(deps);
  const hardware = hardwareArchitecture(deps.host);
  const triple = uvTriple(deps.host);
  if (!triple) {
    throw new Error(`unsupported platform/arch: ${deps.host.platform}/${hardware ?? deps.host.arch}`);
  }
  if (
    manifest.native_layout
    && manifest.native_layout.target !== nativeLayoutTarget(deps.host)
    && !manifest.wasm_layout
  ) {
    throw new Error(`native layout target ${manifest.native_layout.target} is unsupported on this host (${nativeLayoutTarget(deps.host)})`);
  }

  const lock = acquireBootstrapLock(layout.lockDir);
  try {
    const journal: BackendState = readJournal(layout.stateFile) ?? { schema: 1 };
    const resumedFromInterruptedRun = Boolean(journal.in_progress_step);
    const checkpoint = (step: ProvisionStep, detail: string) => {
      journal.in_progress_step = step;
      journal.in_progress_version = manifest.version;
      writeJournal(layout.stateFile, journal);
      report(step, detail);
      log(`[bootstrap] ${step}: ${detail}`);
    };

    // Asked inside the lock, because outside it the answer can change between
    // the check and the work. A caller that already holds the target version is
    // told to do nothing rather than rebuilding an identical environment.
    // `force` carries the one intent this cannot infer: an explicit Reinstall,
    // where the user is reporting an install that detect() calls healthy.
    if (
      !options.force
      && !resumedFromInterruptedRun
      && journal.wheel_version
      && compareVersions(journal.wheel_version, manifest.version) === 0
      && fs.existsSync(venvPython(layout.venvDir, deps.host))
      && !nativeLayoutProblem(payload, layout.venvDir, deps.host)
      && (await selfcheckPasses(venvPython(layout.venvDir, deps.host), layout, deps, signal))
    ) {
      // Garbage collection still runs: Windows-deferred deletions rely on a
      // later run sweeping them, and once the backend is current this path may
      // be every later run.
      cleanupEnvironmentArtifacts(layout, log, {
        previousIsSuperseded:
          fs.existsSync(layout.venvDir) && fs.existsSync(layout.previousVenvDir),
      });
      log(`[bootstrap] already at ${manifest.version}; nothing to do`);
      report("verify-swap", `backend ${manifest.version} already live`);
      enableLayout(layout);
      return journal;
    }

    checkpoint("preflight", `backend home ${layout.home}`);
    for (const dir of [layout.home, layout.binDir, layout.cacheDir, layout.logsDir]) {
      fs.mkdirSync(dir, { recursive: true });
    }
    // Stale staging never blocks a new attempt. Retired previous/rollback
    // environments are discarded only when a complete live+rollback pair
    // proves they are no longer the sole recovery copy.
    cleanupEnvironmentArtifacts(layout, log, {
      previousIsSuperseded: !resumedFromInterruptedRun
        && fs.existsSync(layout.venvDir)
        && fs.existsSync(layout.previousVenvDir),
    });
    try {
      // Best-effort disk check (~1 GB for CPython + venv + cache).
      const stats = fs.statfsSync(layout.home);
      const freeBytes = stats.bavail * stats.bsize;
      if (freeBytes < 1024 * 1024 * 1024) {
        throw new Error(
          `not enough free space at ${layout.home}: ${(freeBytes / 1e6).toFixed(0)} MB available, ~1 GB needed`
        );
      }
    } catch (error) {
      if ((error as Error).message.includes("not enough free space")) {
        throw error;
      }
      // statfs unsupported — skip the check rather than block the install.
    }

    // Provisioning always runs on the pinned managed uv. A system uv meeting a
    // version floor is still whatever architecture it happens to be, and a
    // Homebrew-under-Rosetta or pip-installed copy is how an x86_64 uv — and
    // then an x86_64 CPython — reached an Apple Silicon machine.
    checkpoint("resolve-uv", "locating uv");
    let uvPath: string | undefined;
    {
      const existingManaged = layout.uvExecutable;
      const managed = fs.existsSync(existingManaged)
        ? await probeUvVersion(existingManaged, { spawnImpl: deps.spawnImpl })
        : undefined;
      // Both halves, because the binary already in place may be the pinned
      // version built for the architecture this machine only emulates. Replacing
      // it is what lets Reinstall swap a translated uv for the native one.
      if (managed?.version === manifest.uv.version && managed.triple === triple) {
        uvPath = existingManaged;
        journal.uv_version = managed.version;
        log(`[bootstrap] reusing managed uv ${managed.version} (${triple})`);
      } else {
        const expected = manifest.uv.sha256[triple];
        if (!expected) {
          throw new Error(`no pinned uv checksum for ${triple} in the bundled manifest`);
        }
        const asset = path.join(layout.home, uvAssetName(triple));
        const url = uvDownloadUrl(manifest.uv.version, triple);
        report("resolve-uv", `downloading uv ${manifest.uv.version}`);
        log(`[bootstrap] downloading ${url}`);
        try {
          await downloadFile(url, asset, deps.fetchImpl, signal);
        } catch (error) {
          throw new Error(
            `could not download uv from ${url}: ${(error as Error).message}. `
              + `If this machine blocks GitHub downloads, place the uv binary at ${layout.uvExecutable} manually and retry.`
          );
        }
        verifySha256(asset, expected);
        const extractDir = path.join(layout.home, ".uv-extract");
        fs.rmSync(extractDir, { recursive: true, force: true });
        await extractArchive(asset, extractDir, deps.spawnImpl, signal);
        const uvName = deps.host.platform === "win32" ? "uv.exe" : "uv";
        const extracted = findFileRecursive(extractDir, uvName);
        if (!extracted) {
          throw new Error(`uv binary not found inside the downloaded archive (${asset})`);
        }
        try {
          fs.rmSync(layout.uvExecutable, { force: true });
        } catch {
          // Old binary momentarily locked (AV scan / in use); the retrying
          // rename below rides it out (on POSIX the rename also replaces).
        }
        await renameWithRetry(extracted, layout.uvExecutable);
        if (deps.host.platform !== "win32") {
          fs.chmodSync(layout.uvExecutable, 0o755);
        }
        if (deps.host.platform === "darwin") {
          // Belt-and-braces: extension-host downloads don't set quarantine,
          // but stripping is free when the attribute exists.
          await runCommand("xattr", ["-d", "com.apple.quarantine", layout.uvExecutable], {
            spawnImpl: deps.spawnImpl,
          }).catch(() => undefined);
        }
        fs.rmSync(extractDir, { recursive: true, force: true });
        fs.rmSync(asset, { force: true });
        const probe = await runWithScanRetry(async () => {
          const probed = await probeUvVersion(layout.uvExecutable, { spawnImpl: deps.spawnImpl });
          if (!probed) {
            const error = new Error("uv did not run") as NodeJS.ErrnoException;
            error.code = "EPERM";
            throw error;
          }
          return { code: 0, stdout: probed.version, stderr: "" };
        });
        uvPath = layout.uvExecutable;
        journal.uv_version = probe.stdout;
        log(`[bootstrap] managed uv ${probe.stdout} ready`);
      }
    }
    journal.uv_path = uvPath;
    journal.uv_provenance = "managed";
    writeJournal(layout.stateFile, journal);

    // The bare minor would let uv install the build matching its own binary.
    // Naming the architecture is what pins the interpreter to the hardware, and
    // it also selects a native build already sitting under `<home>/python/`
    // over a translated one — which is what a repair reinstall needs.
    const interpreterRequest = pythonRequest(manifest.python_version, deps.host);
    if (!interpreterRequest) {
      throw new Error(`unsupported platform/arch: ${deps.host.platform}/${hardware}`);
    }
    checkpoint("install-python", `CPython ${manifest.python_version} (uv-managed, ${hardware})`);
    const pythonInstall = await runUv(uvPath, ["python", "install", interpreterRequest], layout, {
      spawnImpl: deps.spawnImpl,
      onLine: log,
      signal,
      timeoutMs: 900_000,
    });
    if (pythonInstall.code !== 0) {
      throw new Error(`uv python install failed: ${pythonInstall.stderr.slice(0, 600)}`);
    }

    checkpoint("create-venv", "building the backend environment (staging)");
    const stagingVenvDir = `${layout.stagingVenvDir}-${randomUUID()}`;
    const venvCreate = await runUv(
      uvPath,
      ["venv", stagingVenvDir, "--python", interpreterRequest],
      layout,
      { spawnImpl: deps.spawnImpl, onLine: log, signal, timeoutMs: 120_000 }
    );
    if (venvCreate.code !== 0) {
      throw new Error(`uv venv failed: ${venvCreate.stderr.slice(0, 600)}`);
    }

    checkpoint("install-wheel", `openphysics ${manifest.version} + pinned dependencies`);
    const stagingPython = venvPython(stagingVenvDir, deps.host);
    const installEnv = venvInstallEnv(deps.host.platform);
    if (installEnv.UV_LINK_MODE === "copy") {
      log("[bootstrap] Windows package isolation: UV_LINK_MODE=copy");
    }
    const depsInstall = await runUv(
      uvPath,
      ["pip", "install", "--python", stagingPython, "-r", payload.requirementsLockPath],
      layout,
      { spawnImpl: deps.spawnImpl, onLine: log, signal, timeoutMs: 900_000, env: installEnv }
    );
    if (depsInstall.code !== 0) {
      throw new Error(`dependency install failed: ${depsInstall.stderr.slice(0, 600)}`);
    }
    const wheelInstall = await runUv(
      uvPath,
      ["pip", "install", "--python", stagingPython, "--no-deps", payload.wheelPath],
      layout,
      { spawnImpl: deps.spawnImpl, onLine: log, signal, timeoutMs: 300_000, env: installEnv }
    );
    if (wheelInstall.code !== 0) {
      throw new Error(`wheel install failed: ${wheelInstall.stderr.slice(0, 600)}`);
    }

    checkpoint("verify-swap", "verifying before going live");
    await stageNativeLayout(payload, stagingVenvDir, deps.host, {
      spawnImpl: deps.spawnImpl,
      signal,
      onLine: log,
    });
    const selfcheck = await runSelfcheck(stagingPython, layout, deps, signal);
    const parsed = selfcheck.report;
    if (selfcheck.code !== 0 || !parsed?.ok) {
      throw new Error(
        `backend selfcheck failed; the staged environment was NOT activated. `
          + `${parsed?.error ?? selfcheck.stderr.slice(0, 400)}`
      );
    }
    if (parsed.skill_source_provenance !== "package") {
      throw new Error(
        `selfcheck served skill-source from '${parsed.skill_source_provenance}' instead of the wheel — refusing to activate`
      );
    }

    if (fs.existsSync(layout.venvDir)) {
      // Renaming a directory does not unlink its loaded descendants. Move the
      // older rollback copy out of the fixed slot instead of deleting it, then
      // install the current live environment as the new one-step rollback.
      await retireEnvironment(layout.previousVenvDir, log);
      await renameWithRetry(layout.venvDir, layout.previousVenvDir);
    }
    // If an interrupted prior swap left `venv` absent and `venv.prev`
    // present, keep that previous environment in place as the rollback copy.
    await renameWithRetry(stagingVenvDir, layout.venvDir);

    delete journal.in_progress_step;
    delete journal.in_progress_version;
    journal.wheel_version = manifest.version;
    journal.python_version = manifest.python_version;
    journal.python_resolved = parsed.python;
    // Both readings, from the interpreter that was just verified: their
    // disagreement is the whole translated-build signal detect() reports.
    journal.python_machine = parsed.machine;
    journal.hardware_architecture = parsed.hardware;
    journal.last_verified_at = new Date().toISOString();
    writeJournal(layout.stateFile, journal);
    cleanupEnvironmentArtifacts(layout, log, {
      previousIsSuperseded: fs.existsSync(layout.venvDir)
        && fs.existsSync(layout.previousVenvDir),
    });
    log(`[bootstrap] backend ${manifest.version} live at ${layout.venvDir}`);
    enableLayout(layout);
    return journal;
  } finally {
    lock.release();
  }
}

/** Swap `venv.prev` back live (one-step rollback after a bad update). */
export async function rollback(deps: BackendDeps): Promise<void> {
  const layout = layoutFor(deps);
  if (!fs.existsSync(layout.previousVenvDir)) {
    throw new Error("no previous backend environment to roll back to");
  }
  const lock = acquireBootstrapLock(layout.lockDir);
  try {
    const parking = `${layout.venvDir}.rollback-${randomUUID()}`;
    if (fs.existsSync(layout.venvDir)) {
      await renameWithRetry(layout.venvDir, parking);
    }
    await renameWithRetry(layout.previousVenvDir, layout.venvDir);
    if (fs.existsSync(parking)) {
      await renameWithRetry(parking, layout.previousVenvDir);
    }
    const journal = readJournal(layout.stateFile) ?? { schema: 1 as const };
    delete journal.wheel_version;
    // A rollback resolves any interrupted provision: clear the in-progress
    // marker so detect() doesn't report "incomplete" over a healthy venv.
    delete journal.in_progress_step;
    delete journal.in_progress_version;
    // Re-learn the now-live version from the rolled-back venv itself.
    const selfcheck = await runCommand(
      venvPython(layout.venvDir, deps.host),
      ["-P", "-m", "openphysics.daemon", "--selfcheck"],
      { cwd: layout.home, spawnImpl: deps.spawnImpl, timeoutMs: 120000 }
    ).catch(() => undefined);
    try {
      const parsed = JSON.parse(selfcheck?.stdout.trim().split(/\r?\n/).pop() ?? "") as SelfcheckReport;
      if (parsed.ok && parsed.version) {
        journal.wheel_version = parsed.version;
        journal.last_verified_at = new Date().toISOString();
      }
    } catch {
      // Leave wheel_version cleared; detect() will offer a reinstall.
    }
    writeJournal(layout.stateFile, journal);
  } finally {
    lock.release();
  }
}

/**
 * Delete the backend (the explicit `Remove Backend…` command). Removes only
 * what we provisioned — never a blind recursive delete of the home — so a
 * custom or mis-set home the user also keeps their own files in loses only the
 * backend's own entries; the home directory itself is removed only once empty.
 */
export async function removeBackend(deps: BackendDeps): Promise<string> {
  const layout = layoutFor(deps);
  // Hold the provision lock so a concurrent setup/update in another window is
  // never half-deleted (acquire throws BootstrapLockHeldError if one is live).
  const lock = acquireBootstrapLock(layout.lockDir);
  try {
    const executionDirectory = layoutExecutionDirectory(layout);
    // An installed interpreter can start layout before the execution namespace
    // exists. Fence that first admission too, so it cannot create a gate while
    // removal is deleting cache. A truly empty/uninstalled home needs no fence.
    const interpreter = [layout.venvDir, layout.previousVenvDir]
      .map(directory => venvPython(directory, deps.host))
      .find(candidate => fs.existsSync(candidate));
    const retainGate = fs.existsSync(executionDirectory) || Boolean(interpreter);
    if (retainGate) {
      const disabled = path.join(executionDirectory, "disabled");
      const alreadyRemoved = fs.existsSync(disabled)
        && fs.readFileSync(disabled, "utf8") === "removed\n"
        && fs.readdirSync(executionDirectory).every(name => name === "disabled" || name === "execution.lock");
      if (!alreadyRemoved) {
        if (!interpreter) {
          throw new Error("Cannot verify that graph layout has stopped because the backend Python is missing. Reinstall the backend, then retry removal.");
        }
        // Use the extension's helper even when removing an older installed
        // wheel. The interpreter and its installed dependencies remain live
        // until the helper has proved that the real OS gate is unoccupied.
        const payload = readBundledPayload(deps.extensionRoot);
        const script = "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('openphysics.layout.maintenance',run_name='__main__')";
        const result = await runCommand(interpreter,
          ["-I", "-c", script, payload.wheelPath, executionDirectory],
          { spawnImpl: deps.spawnImpl, timeoutMs: 10_000 });
        let report: { ok?: boolean; error?: string } = {};
        try { report = JSON.parse(result.stdout.trim().split(/\r?\n/).pop() ?? ""); } catch { /* diagnostic below */ }
        if (result.code !== 0 || report.ok !== true) {
          throw new Error(report.error || result.stderr.slice(0, 600) || "Could not stop graph layout before removing the backend.");
        }
      }
    }
    const known = [
      layout.venvDir,
      layout.stagingVenvDir,
      layout.previousVenvDir,
      layout.pythonInstallDir,
      layout.binDir,
      layout.logsDir,
      layout.stateFile,
      path.join(layout.home, "layout-backend.json"),
    ];
    for (const entry of known) {
      fs.rmSync(entry, { recursive: true, force: true });
    }
    if (retainGate) {
      // Never unlink this inode: a stale daemon can still know its pathname.
      // Keep only its admission tombstone, reclaiming all solver/cache bytes.
      for (const [directory, keep] of [
        [layout.cacheDir, ["layout"]],
        [path.join(layout.cacheDir, "layout"), ["execution"]],
        [executionDirectory, ["execution.lock", "disabled"]],
      ] as const) {
        if (!fs.lstatSync(directory).isDirectory()) {
          throw new Error(`Expected a backend cache directory at ${directory}`);
        }
        for (const entry of fs.readdirSync(directory)) {
          if (!(keep as readonly string[]).includes(entry)) {
            fs.rmSync(path.join(directory, entry), { recursive: true, force: true });
          }
        }
      }
    } else {
      fs.rmSync(layout.cacheDir, { recursive: true, force: true });
    }
    if (fs.existsSync(layout.home)) {
      // Sweep our transient siblings (staging attempts, retired environments,
      // interrupted-swap parking dirs, extract tmp).
      for (const entry of fs.readdirSync(layout.home)) {
        const stagingBase = path.basename(layout.stagingVenvDir);
        const previousBase = path.basename(layout.previousVenvDir);
        if (
          isStagingArtifact(entry, stagingBase)
          || entry.startsWith(`${previousBase}.retired-`)
          || entry.startsWith("venv.rollback-")
          || entry === ".uv-extract"
        ) {
          fs.rmSync(path.join(layout.home, entry), { recursive: true, force: true });
        }
      }
    }
  } finally {
    lock.release();
  }
  // The lock dir is the last thing we own; drop it, then remove the home only
  // once empty (a shared/mis-set home keeps the user's own files).
  fs.rmSync(layout.lockDir, { recursive: true, force: true });
  if (fs.existsSync(layout.home)) {
    try {
      fs.rmdirSync(layout.home);
    } catch {
      // Home still holds files we did not create — leave them and the dir.
    }
  }
  return layout.home;
}
