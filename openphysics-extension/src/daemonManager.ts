import { ChildProcessWithoutNullStreams, spawn } from "node:child_process";
import { createHash, timingSafeEqual } from "node:crypto";
import * as fs from "node:fs";
import { lookup } from "node:dns/promises";
import { isDeepStrictEqual } from "node:util";
import { isIP } from "node:net";
import * as path from "node:path";
import { BackendClient, HealthConnectionError } from "./backendClient";
import { RecordedFloat, checkFailed, identity, refusal, runEngineCheck, safePathRejection, type CheckAnswer, type LookupFailure, type RecordFields } from "./engineCheck";
import { AuthoringMode, authoringDaemonLockPath, detectAuthoringModeFromPath } from "./mode";
import { DaemonConnection, HealthResponse, RecordedEngineIdentity } from "./types";

const READY_PREFIX = "OPENPHYSICS_DAEMON_READY ";
const DAEMON_LOCK_BYTES = 64 * 1024;
// Older backends lack the HTTP schema gate. Read the actual SQLite snapshot
// (including WAL) in the selected interpreter before entering its daemon.
const CHECK_SCHEMA_AND_START = `
import runpy
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

from openphysics.project import ProjectPaths
from openphysics.store.migration import SCHEMA_VERSION, stamped_schema_version

paths = ProjectPaths(Path(sys.argv[2]))
if not paths.authoring_mode:
    try:
        paths.db_path.lstat()
    except FileNotFoundError:
        database_exists = False
    except OSError:
        database_exists = True
    else:
        database_exists = True
    if database_exists:
        def established_stamp():
            stamped = stamped_schema_version(paths.db_path)
            if stamped != 0:
                return stamped
            # The only unstamped workspace this launcher can hand to an
            # older build is an empty database left by first-time setup.
            with closing(sqlite3.connect(
                paths.db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25,
            )) as conn:
                conn.execute("BEGIN")
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version != 0 or conn.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*' LIMIT 1"
                ).fetchone() is None:
                    return version
                return None

        for attempt in range(3):
            try:
                stamped = established_stamp()
            except (OSError, sqlite3.Error, RuntimeError, ValueError):
                stamped = None
            if stamped is not None:
                break
            if attempt < 2:
                time.sleep(0.1)
        if stamped is None or stamped < 0:
            sys.exit(
                "OpenPhysics cannot start this engine because the project database's "
                "schema version could not be established. Check access to graph.db and retry."
            )
    else:
        stamped = 0
    if stamped > SCHEMA_VERSION:
        sys.exit(
            f"OpenPhysics cannot start this engine: the project uses schema v{stamped}, "
            f"and this engine supports up to v{SCHEMA_VERSION}. Install a compatible backend "
            "or restore a project backup from before the migration."
        )
runpy.run_module("openphysics.daemon", run_name="__main__", alter_sys=True)
`;

/** Grace granted after `startupTimeoutMs` before a spawn is treated as failed.
 *
 * The daemon announces itself as soon as it is bound, so the deadline covers a
 * bind on a loaded host, not the composition that follows it. This window
 * absorbs the jitter around that bind: reporting failure while a daemon is
 * seconds from its ready line is the false negative it exists to prevent. */
const READY_GRACE_MS = 5000;

/** Delay before escalating an unready child's SIGTERM to SIGKILL (POSIX only). */
const KILL_ESCALATION_MS = 2000;

/** How often the unowned stop path re-reads `daemon.json`. */
const LOCK_RELEASE_POLL_MS = 250;

/** Deadline for a `/health` probe against an already-running daemon.
 *
 * Decoupled from `startupTimeoutMs`: a daemon whose event-loop thread is
 * briefly starved by a CPU-bound worker is slow, not dead, and a probe that
 * gives up in the seconds the stream cadence assumes turns that into a
 * respawn. */
const HEALTH_PROBE_TIMEOUT_MS = 10_000;

/** First back-off after a failed spawn, doubling to `MAX_SPAWN_BACKOFF_MS`. */
const BASE_SPAWN_BACKOFF_MS = 5_000;
const MAX_SPAWN_BACKOFF_MS = 60_000;

/**
 * The ready line the daemon prints on stdout carries the per-run bearer token.
 * Render it for the output channel with the token removed; an unparseable line
 * is dropped entirely rather than echoed, since it may still hold the token.
 */
function redactReadyLine(line: string): string {
  try {
    const payload = JSON.parse(line.slice(READY_PREFIX.length));
    if (payload && typeof payload === "object" && "token" in payload) {
      (payload as Record<string, unknown>).token = "<redacted>";
    }
    return READY_PREFIX + JSON.stringify(payload);
  } catch {
    return `${READY_PREFIX}<unparsed; redacted>`;
  }
}

export interface DaemonConfig {
  urlOverride?: string;
  /**
   * Absolute path to the Python interpreter that runs the daemon
   * (`<pythonPath> -P -m openphysics.daemon ...`). Normally derived from the
   * provisioned backend home; the `openphysics.daemon.pythonPath` setting is a
   * dev override pointing at a checkout's `.venv`. Empty when no backend is
   * provisioned and no override is set — daemon startup then fails fast with an
   * actionable error pointing at finishing the install.
   */
  pythonPath: string;
  startupTimeoutMs: number;
  idleTimeoutSeconds: number;
}

export class MissingPythonPathError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "MissingPythonPathError";
  }
}

export interface DaemonLock extends RecordFields {
  pid: number;
  port: number;
  project_root: string;
  started_at: string;
  host?: unknown;
  token?: string;
}

export const WINDOW_CLOSED = Symbol("extension closed");

export interface DaemonStartup {
  signal: AbortSignal;
  onReady(client: BackendClient): void;
}

/** Timer seam so the ready-line deadline and its grace window are drivable from
 * tests without a fake-timer library. */
export type ScheduleTimer = (fn: () => void, ms: number) => unknown;
export type CancelTimer = (handle: unknown) => void;

export interface DaemonManagerOptions {
  workspaceRoot: string;
  config: DaemonConfig;
  /**
   * This extension's own version, handed to the daemon at spawn so a run is
   * stamped with the (backend, frontend) pair rather than the backend alone.
   * Absent when nothing spawned the daemon from an extension host (bare CLI,
   * MCP), and the env var is then omitted rather than guessed at.
   */
  frontendVersion?: string;
  appendLine?: (line: string) => void;
  spawnProcess?: typeof spawn;
  checkProcess?: typeof runEngineCheck;
  fetchImpl?: typeof fetch;
  scheduleTimer?: ScheduleTimer;
  cancelTimer?: CancelTimer;
}

export interface UrlOverrideInspection {
  globalValue?: string;
  workspaceValue?: string;
  workspaceFolderValue?: string;
}

/** Accept the override only from VS Code's machine/global setting layer.
 *
 * The package manifest declares machine scope, but inspecting the contributing
 * layers is a defense against an existing workspace setting, an older manifest,
 * or a configuration API regression making a less-trusted value effective.
 */
export function readMachineScopedUrlOverride(
  inspection: UrlOverrideInspection | undefined,
): string | undefined {
  const workspaceValue = inspection?.workspaceValue?.trim();
  const folderValue = inspection?.workspaceFolderValue?.trim();
  if (workspaceValue || folderValue) {
    throw new Error(
      "OpenPhysics: `openphysics.daemon.urlOverride` is a machine-only developer setting; remove it from workspace or folder settings."
    );
  }
  const globalValue = inspection?.globalValue?.trim();
  return globalValue || undefined;
}

interface ValidatedOverride {
  baseUrl: string;
  host: string;
  port: number;
}

interface PreInitEngine {
  client: BackendClient;
  child: ChildProcessWithoutNullStreams;
  connection: DaemonConnection;
}

interface RecordRead {
  record: RecordFields | null;
  absent?: boolean;
  unreadable?: boolean;
}

export type EngineStopTarget = { child: ChildProcessWithoutNullStreams } | { record: RecordedEngineIdentity };

type Lookup = { connection: DaemonConnection } | { outcome: LookupFailure | "none" };

export class DaemonManager {
  private readonly lifetime = new AbortController();
  private readonly checkProcess: typeof runEngineCheck;
  private readonly checks = new Set<Promise<CheckAnswer>>();
  private readonly workspaceRoot: string;
  private readonly authoringMode: AuthoringMode;
  private config: DaemonConfig;
  private readonly frontendVersion?: string;
  private readonly appendLine: (line: string) => void;
  private readonly spawnProcess: typeof spawn;
  private readonly fetchImpl?: typeof fetch;
  private readonly scheduleTimer: ScheduleTimer;
  private readonly cancelTimer: CancelTimer;
  private spawnedProcess?: ChildProcessWithoutNullStreams;
  private readonly spawnedChildren = new WeakMap<DaemonConnection, ChildProcessWithoutNullStreams>();
  private readonly clientChildren = new WeakMap<BackendClient, { child: ChildProcessWithoutNullStreams; generation: string }>();
  private readonly exitedChildren = new WeakSet<ChildProcessWithoutNullStreams>();
  private preInit?: PreInitEngine;
  private retainedRecord?: RecordFields;
  // A foreign reply invalidates stop credentials already issued for that peer.
  private readonly lastForeign = new Map<string, { foreign: boolean }>();
  private readonly clientWitness = new WeakMap<BackendClient, object | undefined>();
  /** The spawn a caller is already waiting on, while its child is unready.
   *
   * A second `connectOrStart` joins it instead of spawning: two daemons racing
   * for one project's lock is how a slow start became a pile-up. */
  private pendingSpawn?: Promise<DaemonConnection>;
  private pendingSpawnChild?: ChildProcessWithoutNullStreams;
  private signalledChild?: ChildProcessWithoutNullStreams;
  private spawnFailures = 0;
  private nextSpawnAllowedAt = 0;

  constructor(options: DaemonManagerOptions) {
    this.workspaceRoot = canonicalProjectPath(options.workspaceRoot);
    this.authoringMode = detectAuthoringModeFromPath(this.workspaceRoot);
    this.config = options.config;
    this.frontendVersion = options.frontendVersion;
    this.appendLine = options.appendLine ?? (() => undefined);
    this.spawnProcess = options.spawnProcess ?? spawn;
    this.checkProcess = options.checkProcess ?? runEngineCheck;
    this.fetchImpl = options.fetchImpl;
    this.scheduleTimer = options.scheduleTimer ?? ((fn, ms) => setTimeout(fn, ms));
    this.cancelTimer = options.cancelTimer
      ?? ((handle) => clearTimeout(handle as ReturnType<typeof setTimeout>));
  }

  /** Replace the frozen construction-time config. A provision changes what
   * the config resolves (the venv interpreter exists only afterwards), and
   * the manager outlives it. */
  setConfig(config: DaemonConfig): void {
    this.config = config;
  }

  /** Whether a spawned child is still waiting for its ready line. */
  get spawnInFlight(): boolean {
    return this.pendingSpawn !== undefined;
  }

  /** Clear the failed-spawn back-off. The user's Start and Restart commands are
   * a fresh decision to spawn, so they are never refused by it. */
  resetSpawnBackoff(): void {
    this.spawnFailures = 0;
    this.nextSpawnAllowedAt = 0;
  }

  async connectOrStart(startup?: DaemonStartup, replace = false): Promise<DaemonConnection> {
    const signal = startup ? AbortSignal.any([startup.signal, this.lifetime.signal]) : this.lifetime.signal;
    signal.throwIfAborted();
    const deadline = performance.now() + HEALTH_PROBE_TIMEOUT_MS;
    if (this.config.urlOverride?.trim()) return this.connectionFromOverride(deadline, signal);

    for (;;) {
      if (this.pendingSpawn) return this.pendingSpawn;
      const before = this.readRecord();
      // Keep the observed identity even when Stop or a checker failure cuts
      // discovery short and the next caller finds that the record is gone.
      this.retainedRecord ??= before.record ?? undefined;
      const owned = this.preInit;
      if (owned) {
        const attached = await this.fromPreInit(owned, before.record, replace, deadline, signal);
        signal.throwIfAborted();
        if (attached) return attached;
      }

      const found = await this.lookup(before, deadline, signal);
      signal.throwIfAborted();
      if ("connection" in found) {
        if (isDeepStrictEqual(this.retainedRecord, before.record)) this.retainedRecord = undefined;
        if (!replace) return found.connection;
      }

      const retained = this.retainedRecord;
      if (retained && !isDeepStrictEqual(retained, before.record)) {
        const previous = await this.decideStart(retained, "unclear", deadline, signal, replace);
        signal.throwIfAborted();
        if (typeof previous !== "string") return previous;
        if (this.retainedRecord === retained) this.retainedRecord = undefined;
      }

      let changed = false;
      if ("outcome" in found && found.outcome !== "none") {
        this.retainedRecord ??= before.record ?? undefined;
        const decision = await this.decideStart(before.record, found.outcome, deadline, signal, replace);
        signal.throwIfAborted();
        if (typeof decision !== "string") return decision;
        changed = decision === "changed";
        if (isDeepStrictEqual(this.retainedRecord, before.record)) this.retainedRecord = undefined;
      }
      // No await between the generation comparison and the spawn. The engine
      // itself owns publication, including replacement of a rejected record.
      const current = this.readRecord();
      const anotherSurvivor = this.retainedRecord && !isDeepStrictEqual(this.retainedRecord, before.record);
      if (changed || anotherSurvivor || !isDeepStrictEqual(current, before) || (this.preInit && this.preInit !== owned)) {
        if (performance.now() < deadline) continue;
        throw new Error(`The engine record changed during the check${identity(current.record ?? before.record)}. Try again.`);
      }
      if (this.pendingSpawn) return this.pendingSpawn;
      const waitMs = this.nextSpawnAllowedAt - Date.now();
      if (waitMs > 0) {
        throw new Error(
          `OpenPhysics engine start is backing off for ${Math.ceil(waitMs / 1000)} s after a failed start.`
        );
      }
      this.retainedRecord = undefined;
      return this.spawnDaemon(startup);
    }
  }

  private async fromPreInit(
    owned: PreInitEngine,
    record: RecordFields | null, replace: boolean, deadline: number, signal: AbortSignal,
  ): Promise<DaemonConnection | undefined> {
    const { baseUrl } = owned.connection;
    const port = Number(new URL(baseUrl).port);
    // Once the wizard publishes this child's record, normal discovery owns it.
    if (record && record.pid === owned.child.pid && record.port === port) {
      this.preInit = undefined;
      return;
    }
    let health: HealthResponse | undefined;
    try {
      health = await this.healthCheck(baseUrl, deadline, signal);
    } catch {
      signal.throwIfAborted();
    }
    signal.throwIfAborted();
    if (this.preInit !== owned) return;
    const which = identity({ pid: owned.child.pid, port });
    if (health && !this.identifiesProject(health, baseUrl)) {
      throw new Error(`Another project answered at the port of the engine this window started${which}. `
        + "If you own the process, check that it serves this project before ending it. Once it stops, try again.");
    }
    if (!health) {
      throw new Error(`The engine this window started${which} is still running and did not answer for this project. `
        + "Use OpenPhysics: Stop Engine. If that fails and you own the process, check that it serves this project "
        + "before ending it. Once it stops, try again.");
    }
    if (!replace) return owned.connection;
    // A pre-init child has no publication to tell it a successor took over.
    const exited = this.waitForChildExit(owned.child, Math.max(1, deadline - performance.now()), signal);
    await this.createClient(owned.connection, false).shutdownDaemon();
    if (!await exited) {
      signal.throwIfAborted();
      throw new Error(`The engine this window started${which} may be shutting down. Try again in a moment.`);
    }
  }

  private async decideStart(record: RecordFields | null, outcome: LookupFailure, deadline: number,
    signal: AbortSignal, replace: boolean): Promise<"start" | "changed" | DaemonConnection> {
    const answer = await this.check(record, outcome, deadline, signal);
    signal.throwIfAborted();
    if (answer.decision === "start" || answer.decision === "changed") return answer.decision;
    if (answer.decision === "stopping_changed" && !replace) {
      // Only attachment is possible here. A slow checker cannot consume the replacement lookup's time.
      const replacement = await this.lookup(this.readRecord(), performance.now() + HEALTH_PROBE_TIMEOUT_MS, signal);
      signal.throwIfAborted();
      if ("connection" in replacement) return replacement.connection;
    }
    throw refusal(answer, this.lockPath(), this.workspaceRoot, this.config.pythonPath);
  }

  private async check(record: RecordFields | null, outcome: LookupFailure, deadline: number,
    signal: AbortSignal): Promise<CheckAnswer> {
    const pythonPath = this.config.pythonPath.trim();
    if (!pythonPath || !path.isAbsolute(pythonPath)) {
      throw checkFailed("the interpreter path is missing or is not absolute", record);
    }
    const pending = this.checkProcess({ pythonPath, root: this.workspaceRoot, env: this.engineEnv(),
      recordPath: this.lockPath(), record, outcome, deadline, signal, appendLine: this.appendLine });
    this.checks.add(pending);
    try {
      return await pending;
    } catch (error) {
      signal.throwIfAborted();
      throw checkFailed(formatError(error), record);
    } finally {
      this.checks.delete(pending);
    }
  }

  async waitForChecks(): Promise<void> {
    await Promise.allSettled(this.checks);
  }

  /** Re-resolve credentials after a protected request reports 401.
   *
   * Token rotation is evidence of a daemon restart/takeover, so this path must
   * re-read the lock and repeat the unauthenticated /health project-identity
   * check. It deliberately does not spawn: retrying a rejected write against a
   * newly spawned daemon would be a materially different recovery operation.
   */
  async refreshConnection(): Promise<DaemonConnection> {
    const deadline = performance.now() + HEALTH_PROBE_TIMEOUT_MS;
    if (this.config.urlOverride?.trim()) {
      const connection = await this.connectionFromOverride(deadline, this.lifetime.signal);
      if (!connection.token) {
        throw new Error(
          "OpenPhysics engine URL override has no bearer token from an exact matching project lock."
        );
      }
      return connection;
    }
    const found = await this.lookup(this.readRecord(), deadline, this.lifetime.signal);
    if (!("connection" in found)) {
      throw new Error(
        "OpenPhysics engine credentials could not be refreshed from a live, matching lock."
      );
    }
    const { connection } = found;
    if (!connection.token) {
      throw new Error("OpenPhysics engine lock is missing its bearer token.");
    }
    return connection;
  }

  createClient(connection: DaemonConnection, refreshCredentials = true): BackendClient {
    const client = new BackendClient(connection.baseUrl, {
      token: connection.token,
      recordedEngine: connection.recordedEngine,
      identifiesProject: (health, url) => this.identifiesProject(health, url),
      fetchImpl: this.fetchImpl,
      redirect: "error",
      refreshConnection: refreshCredentials && connection.token
        ? () => this.refreshConnection()
        : undefined,
      onCredentialRefresh: refreshed => this.witnessClient(refreshed),
    });
    this.witnessClient(client);
    const child = this.spawnedChildren.get(connection);
    if (child) this.clientChildren.set(client, { child, generation: client.connectionGeneration });
    return client;
  }

  private witnessClient(client: BackendClient): void {
    const observation = this.lastForeign.get(client.url);
    this.clientWitness.set(client, observation?.foreign ? {} : observation);
  }

  private identifiesProject(health: HealthResponse, url: string): boolean {
    const matches = healthServesProject(health, this.workspaceRoot);
    if (matches) {
      const previous = this.lastForeign.get(url);
      if (previous) previous.foreign = false;
    } else {
      this.lastForeign.set(url, { foreign: true });
    }
    return matches;
  }

  ownedPreInitClient(): BackendClient | undefined {
    return this.preInit?.client;
  }

  canRequestShutdown(client: BackendClient): boolean {
    const observation = this.lastForeign.get(client.url);
    return !observation?.foreign && observation === this.clientWitness.get(client);
  }

  startDaemon(startup?: DaemonStartup): Promise<DaemonConnection> {
    return this.connectOrStart(startup, true);
  }

  private engineEnv(): NodeJS.ProcessEnv {
    const env: NodeJS.ProcessEnv = {
      ...process.env,
      OPENPHYSICS_PROJECT_ROOT: this.workspaceRoot
    };
    if (this.frontendVersion) {
      env.OPENPHYSICS_FRONTEND_VERSION = this.frontendVersion;
    }
    return env;
  }

  private async spawnDaemon(startup?: DaemonStartup): Promise<DaemonConnection> {
    startup?.signal.throwIfAborted();
    const pythonPath = this.config.pythonPath?.trim();
    if (!pythonPath) {
      throw new MissingPythonPathError(
        "OpenPhysics isn't finished installing. Run "
          + "'OpenPhysics: Install or Update' to finish, or set "
          + "`openphysics.daemon.pythonPath` to a checkout interpreter for development."
      );
    }
    if (!fs.existsSync(pythonPath)) {
      throw new MissingPythonPathError(
        `OpenPhysics: configured \`openphysics.daemon.pythonPath\` does not exist on disk: ${pythonPath}`
      );
    }
    const daemonArgs = [
      "--project-root",
      this.workspaceRoot,
      "--host",
      "127.0.0.1",
      "--port",
      "0",
      "--idle-timeout-seconds",
      String(this.config.idleTimeoutSeconds)
    ];
    const invocation = ["-P", "-m", "openphysics.daemon", ...daemonArgs];
    let checkSchema = true;
    try {
      checkSchema = fs.lstatSync(
        path.join(this.workspaceRoot, ".openphysics", "graph.db"), { throwIfNoEntry: false }
      ) !== undefined;
    } catch {
      // An inaccessible path still needs the interpreter's admission check.
    }
    const args = checkSchema
      ? ["-P", "-c", CHECK_SCHEMA_AND_START, ...daemonArgs]
      : invocation;
    this.appendLine(`Starting OpenPhysics engine: ${pythonPath} ${invocation.join(" ")}`);
    const child = this.spawnProcess(pythonPath, args, { cwd: this.workspaceRoot, env: this.engineEnv() });
    this.spawnedProcess = child;
    child.stderr.on("data", chunk => {
      const text = String(chunk).trimEnd();
      if (text) {
        this.appendLine(text);
      }
    });
    child.on("exit", (code, signal) => {
      this.exitedChildren.add(child);
      this.appendLine(`OpenPhysics engine exited: code=${code ?? "null"} signal=${signal ?? "null"}`);
      if (this.signalledChild === child) this.signalledChild = undefined;
      if (this.preInit?.child === child) this.preInit = undefined;
      if (this.spawnedProcess === child) {
        this.spawnedProcess = undefined;
      }
    });

    const pending = this.awaitReadyLine(child, startup);
    this.pendingSpawn = pending;
    this.pendingSpawnChild = child;
    return pending;
  }

  /** Await one child's ready line, owning the pending-spawn slot and the
   * failed-spawn back-off for its lifetime. */
  private async awaitReadyLine(
    child: ChildProcessWithoutNullStreams,
    startup?: DaemonStartup,
  ): Promise<DaemonConnection> {
    try {
      const connection = await this.waitForReadyLine(child, startup?.signal);
      this.spawnedChildren.set(connection, child);
      if (startup) {
        // Use the child's own credentials for shutdown, including if another
        // engine publishes a lock before the request reaches it.
        const client = this.createClient(connection, false);
        if (startup.signal.aborted) {
          if (startup.signal.reason === WINDOW_CLOSED) startup.signal.throwIfAborted();
          try {
            await client.shutdownDaemon();
          } catch (error) {
            this.appendLine(`OpenPhysics engine shutdown request failed: ${formatError(error)}`);
          }
          startup.signal.throwIfAborted();
        }
        startup.onReady(client);
      }
      this.resetSpawnBackoff();
      if (!connection.initialized && this.spawnedProcess === child) {
        this.preInit = { connection, child, client: this.createClient(connection, false) };
      }
      return connection;
    } catch (error) {
      if (startup?.signal.aborted) throw error;
      this.spawnFailures += 1;
      const backoffMs = Math.min(
        MAX_SPAWN_BACKOFF_MS,
        BASE_SPAWN_BACKOFF_MS * 2 ** (this.spawnFailures - 1),
      );
      this.nextSpawnAllowedAt = Date.now() + backoffMs;
      this.appendLine(
        `OpenPhysics engine start failed; not spawning again for ${Math.ceil(backoffMs / 1000)} s.`
      );
      throw error;
    } finally {
      if (this.pendingSpawnChild === child) {
        this.pendingSpawn = undefined;
        this.pendingSpawnChild = undefined;
      }
    }
  }

  dispose(): Promise<void> {
    this.lifetime.abort();
    this.preInit = undefined;
    return this.waitForChecks();
  }

  /** The recorded daemon, or nothing when the file is absent or undecodable.
   *
   * A discard is reported: an unreadable lock is exactly what a maintainer
   * reads the output channel for, and it left no trace at all. The file itself
   * stays — a torn read of a lock a starting daemon is publishing looks the
   * same from here, and deleting it would evict a live daemon's record. */
  readLock(): DaemonLock | undefined {
    const { record } = this.readRecord();
    return isDaemonLock(record) ? record : undefined;
  }

  private readRecord(report = true): RecordRead {
    const lockPath = this.lockPath();
    try {
      const raw = readLockRecord(lockPath);
      if (isDaemonLock(raw)) return { record: raw };
      if (report) this.appendLine(`The OpenPhysics engine record at ${lockPath} has missing or invalid fields.`);
      return { record: raw && typeof raw === "object" && !Array.isArray(raw) ? raw as RecordFields : null };
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code === "ENOENT" || code === "ENOTDIR") return { record: null, absent: true };
      if (code === "ELOOP") return { record: null };
      if (report) this.appendLine(`OpenPhysics could not read the engine record at ${lockPath} (${formatError(error)}).`);
      // A decoding failure is malformed input. A system error other than a
      // missing path is an inaccessible record, which cannot authorize launch.
      return code && code !== "ERR_ENCODING_INVALID_ENCODED_DATA"
        ? { record: null, unreadable: true } : { record: null };
    }
  }

  private async lookup(read: RecordRead, deadline: number, signal: AbortSignal): Promise<Lookup> {
    const lock = read.record;
    if (!lock) return { outcome: read.unreadable ? "indeterminate" : "none" };
    const lockPath = this.lockPath();
    const port = lock.port;
    if (!isEnginePort(port)) {
      return { outcome: "no_port" };
    }
    const host = recordedEngineHost(lock.host);
    if (!host) {
      this.appendLine(`Ignoring OpenPhysics engine lock at ${lockPath} because it names a host outside the loopback rule.`);
      return { outcome: "unclear" };
    }
    let refused = false;
    try {
      // Resolve localhost once. Only a numeric loopback may be asked and then
      // receive credentials, even when the name has more than one address.
      const hosts = host === "localhost" ? await localhostAddresses(deadline, signal) : [host];
      for (const address of hosts) {
        const baseUrl = `http://${urlHost(address)}:${port}`;
        let health: HealthResponse;
        try {
          health = await this.healthCheck(baseUrl, deadline, signal);
        } catch (error) {
          signal.throwIfAborted();
          this.appendLine(`The engine health request at ${baseUrl} failed (${formatError(error)}).`);
          if (!(error instanceof HealthConnectionError)) throw error;
          refused ||= connectionRefused(error);
          continue;
        }
        signal.throwIfAborted();
        if (!this.identifiesProject(health, baseUrl)) {
          this.appendLine(`Another project answered the engine health request at ${baseUrl}.`);
          return { outcome: "other" };
        }
        return { connection: { baseUrl, source: "lock", initialized: health.initialized,
          token: typeof lock.token === "string" ? lock.token : undefined, recordedEngine: engineIdentity(lock) } };
      }
    } catch (error) {
      signal.throwIfAborted();
      return { outcome: "unclear" };
    }
    return { outcome: refused ? "refused" : "unclear" };
  }

  private async connectionFromOverride(deadline: number, signal: AbortSignal): Promise<DaemonConnection> {
    const override = validateUrlOverride(this.config.urlOverride || "");
    const health = await this.healthCheck(override.baseUrl, deadline, signal);
    signal.throwIfAborted();
    if (!this.identifiesProject(health, override.baseUrl)) {
      throw new Error(
        "OpenPhysics engine URL override rejected: /health serves a different project."
      );
    }
    const lock = this.overrideLock(override);
    return {
      baseUrl: override.baseUrl,
      source: "override",
      initialized: health.initialized,
      token: lock?.token,
      recordedEngine: engineIdentity(lock),
    };
  }

  private overrideLock(override: ValidatedOverride): DaemonLock | undefined {
    const lock = this.readLock();
    if (
      !lock?.token
      || canonicalProjectPath(lock.project_root) !== this.workspaceRoot
      || lock.port !== override.port
      || canonicalLoopbackHost(defaultRecordedHost(lock.host)) !== override.host
    ) {
      return undefined;
    }
    return lock;
  }

  private async healthCheck(baseUrl: string, deadline: number, signal: AbortSignal) {
    const remaining = Math.ceil(deadline - performance.now());
    if (remaining <= 0) throw new DOMException("Timeout", "TimeoutError");
    const health = await new BackendClient(baseUrl, {
      timeoutMs: remaining,
      fetchImpl: this.fetchImpl,
      redirect: "error",
    }).health(signal);
    if (performance.now() >= deadline) throw new DOMException("Timeout", "TimeoutError");
    return health;
  }

  /** Capture the child handle or verified generation before dispatching shutdown. */
  stopTarget(client?: BackendClient): EngineStopTarget | undefined {
    if (!client) return this.signalledChild && { child: this.signalledChild };
    const owned = this.clientChildren.get(client);
    if (owned?.generation === client.connectionGeneration) return { child: owned.child };
    return client.recordedEngine && { record: client.recordedEngine };
  }

  /** The child exit or release of its generation confirms shutdown. A closed
   * port alone cannot confirm it because the engine can still be draining work. */
  waitForStopped(timeoutMs: number, target?: EngineStopTarget, signal?: AbortSignal): Promise<boolean> {
    if (!target || signal?.aborted) return Promise.resolve(false);
    return "child" in target
      ? this.waitForChildExit(target.child, timeoutMs, signal)
      : this.waitForLockRelease(target.record, timeoutMs, signal);
  }

  private waitForChildExit(
    child: ChildProcessWithoutNullStreams,
    timeoutMs: number,
    signal?: AbortSignal,
  ): Promise<boolean> {
    if (this.exitedChildren.has(child)) return Promise.resolve(true);
    if (signal?.aborted) return Promise.resolve(false);
    return new Promise<boolean>(resolve => {
      let settled = false;
      const finish = (stopped: boolean): void => {
        if (settled) {
          return;
        }
        settled = true;
        child.off("exit", onExit);
        signal?.removeEventListener("abort", onAbort);
        this.cancelTimer(handle);
        resolve(stopped);
      };
      // Both bindings are assigned before either can fire, so `finish` never
      // reaches one of them uninitialized whichever arrives first.
      const onAbort = (): void => finish(false);
      const onExit = (): void => finish(true);
      const handle = this.scheduleTimer(() => finish(false), timeoutMs);
      child.once("exit", onExit);
      signal?.addEventListener("abort", onAbort, { once: true });
    });
  }

  private waitForLockRelease(initial: RecordedEngineIdentity, timeoutMs: number, signal?: AbortSignal): Promise<boolean> {
    const released = () => {
      const current = this.readRecord(false);
      const record = current.record;
      const identity = record && isEnginePort(record.port) && recordedEngineHost(record.host)
        ? engineIdentity(record) : undefined;
      return current.absent === true || (identity !== undefined && (
        identity.pid !== initial.pid || identity.startedAt !== initial.startedAt
      ));
    };
    if (released()) return Promise.resolve(true);
    return new Promise<boolean>(resolve => {
      // One timer at a time: the bound is spent a poll interval per tick rather
      // than held by a second timer racing this one.
      let remaining = timeoutMs;
      let timer: unknown;
      const finish = (stopped: boolean) => {
        this.cancelTimer(timer);
        signal?.removeEventListener("abort", onAbort);
        resolve(stopped);
      };
      const onAbort = () => finish(false);
      const poll = (): void => {
        if (released()) {
          finish(true);
          return;
        }
        remaining -= LOCK_RELEASE_POLL_MS;
        if (remaining <= 0) {
          finish(false);
          return;
        }
        timer = this.scheduleTimer(poll, Math.min(LOCK_RELEASE_POLL_MS, remaining));
      };
      timer = this.scheduleTimer(poll, Math.min(LOCK_RELEASE_POLL_MS, remaining));
      signal?.addEventListener("abort", onAbort, { once: true });
    });
  }

  /** Terminate a spawned daemon that never announced itself.
   *
   * A daemon publishes its lock *before* printing its ready line, and a running
   * daemon self-reaps once it sees a lock that is not its own. So a child we
   * gave up on is not inert: left alive it goes on to seize the project and
   * evict the daemon the user is still using. Only ever called for a child that
   * never reached ready, which therefore never published a lock and cannot have
   * been adopted by another extension host.
   *
   * On POSIX this sends SIGTERM and escalates; on Windows `kill()` is already an
   * unconditional terminate and the escalation is a no-op.
   */
  private terminateUnreadyChild(child: ChildProcessWithoutNullStreams): (() => void) | undefined {
    let exited = false;
    // `exitCode` stays null for a signal-terminated process (the signal lands in
    // `signalCode`), so it cannot answer "has this child died yet?" for the very
    // case this escalation exists to handle. The exit event is the authority.
    child.once("exit", () => {
      exited = true;
    });
    try {
      if (child.kill() === false) return;
      this.signalledChild = child;
    } catch {
      return;
    }
    // A child that has not announced itself may not service SIGTERM promptly,
    // so the escalation follows. It targets this exact child: the generation
    // guard belongs on the bookkeeping (`spawnedProcess` is cleared only by the
    // owning child's own exit), never on the signal — keyed on the field, the
    // escalation the timed-out child needs is skipped the moment its successor
    // is spawned, which is what left it alive to seize the project.
    const escalation = this.scheduleTimer(() => {
      if (exited) {
        return;
      }
      try {
        child.kill("SIGKILL");
      } catch {
        // The child exited between the checks; nothing to escalate.
      }
    }, KILL_ESCALATION_MS);
    return () => this.cancelTimer(escalation);
  }

  private waitForReadyLine(child: ChildProcessWithoutNullStreams, signal?: AbortSignal): Promise<DaemonConnection> {
    return new Promise((resolve, reject) => {
      let buffer = "";
      let diagnostics = "";
      let settled = false;
      let graceTimer: unknown;
      let cancelStopEscalation: (() => void) | undefined;
      // The deadline no longer decides the outcome: a daemon that is merely slow
      // becomes ready shortly after it and is adopted. Only the grace window
      // expiring means the spawn genuinely failed.
      const timer = this.scheduleTimer(() => {
        this.appendLine(
          `OpenPhysics engine has not signalled ready after ${this.config.startupTimeoutMs} ms; `
          + `waiting a further ${READY_GRACE_MS} ms before giving up.`
        );
        graceTimer = this.scheduleTimer(() => {
          this.terminateUnreadyChild(child);
          finish(undefined, new Error("Timed out waiting for the OpenPhysics engine to start."));
        }, READY_GRACE_MS);
      }, this.config.startupTimeoutMs);

      const finish = (connection?: DaemonConnection, error?: Error) => {
        if (settled) {
          return;
        }
        settled = true;
        this.cancelTimer(timer);
        if (graceTimer !== undefined) {
          this.cancelTimer(graceTimer);
        }
        child.stdout.off("data", onData);
        child.stderr.off("data", onStderr);
        child.off("exit", onExit);
        signal?.removeEventListener("abort", onStop);
        if (connection) {
          cancelStopEscalation?.();
          resolve(connection);
        } else {
          reject(error ?? new Error("The OpenPhysics engine did not start."));
        }
      };

      const onStop = (): void => {
        if (signal?.reason === WINDOW_CLOSED) return;
        this.cancelTimer(timer);
        if (graceTimer !== undefined) this.cancelTimer(graceTimer);
        // Keep listening for a ready line already in transit. A ready child
        // is shut down through the connection it announced.
        cancelStopEscalation = this.terminateUnreadyChild(child);
      };

      const onExit = (code: number | null, signal: NodeJS.Signals | null) => {
        const rejected = code === 2 ? safePathRejection(diagnostics) : undefined;
        finish(undefined, new Error(rejected
          ? `Check openphysics.daemon.pythonPath: ${rejected}.`
          : `OpenPhysics engine exited before ready: code=${code ?? "null"} signal=${signal ?? "null"}`));
      };

      const onStderr = (chunk: Buffer) => {
        diagnostics = (diagnostics + String(chunk)).slice(-4096);
      };

      const onData = (chunk: Buffer) => {
        buffer += chunk.toString("utf8");
        const lines = buffer.split(/\r?\n/);
        buffer = lines.pop() ?? "";
        for (const line of lines) {
          const trimmed = line.trim();
          if (!trimmed) {
            continue;
          }
          // The ready line carries the daemon bearer token. Never let it reach
          // the output channel: users screenshot and paste that panel into bug
          // reports. The backend keeps the token out of its own logs for the
          // same reason (daemon_runtime.ready_line).
          this.appendLine(trimmed.startsWith(READY_PREFIX) ? redactReadyLine(trimmed) : trimmed);
          if (trimmed.startsWith(READY_PREFIX)) {
            try {
              const payload = JSON.parse(trimmed.slice(READY_PREFIX.length));
              const host = String(payload.host || "127.0.0.1");
              const port = Number(payload.port);
              finish({
                baseUrl: `http://${host}:${port}`,
                source: "spawned",
                initialized: Boolean(payload.initialized),
                token: typeof payload.token === "string" ? payload.token : undefined
              });
            } catch (error) {
              finish(undefined, new Error(`Malformed OpenPhysics engine ready line: ${formatError(error)}`));
            }
          }
        }
      };

      child.stdout.on("data", onData);
      child.stderr.on("data", onStderr);
      child.on("exit", onExit);
      signal?.addEventListener("abort", onStop, { once: true });
      if (signal?.aborted) onStop();
    });
  }

  private lockPath(): string {
    // In authoring mode the daemon publishes its lock under the marker dir, not
    // `.openphysics/` (mirror of Python `authoring_daemon_lock_path`), so the
    // extension must read the same path to reconnect to a running authoring daemon
    // instead of spawning a duplicate.
    if (this.authoringMode === "authoring") {
      return authoringDaemonLockPath(this.workspaceRoot);
    }
    return path.join(this.workspaceRoot, ".openphysics", "daemon.json");
  }
}

function readLockRecord(lockPath: string): unknown {
  const requireRegular = (stat: fs.Stats): void => {
    if (!stat.isFile()) {
      throw new Error("not a regular file");
    }
  };
  // Match daemon_runtime.read_daemon_lock: check the path before opening it,
  // then check the descriptor in case the path was replaced in between.
  requireRegular(fs.statSync(lockPath));
  const flags = fs.constants.O_RDONLY | (fs.constants.O_NONBLOCK ?? 0) | (fs.constants.O_NOCTTY ?? 0);
  const fd = fs.openSync(lockPath, flags);
  try {
    const opened = fs.fstatSync(fd);
    requireRegular(opened);
    const bytes = Buffer.alloc(DAEMON_LOCK_BYTES);
    let length = 0;
    if (opened.size <= bytes.length) {
      while (length < bytes.length) {
        const read = fs.readSync(fd, bytes, length, bytes.length - length, null);
        if (read === 0) break;
        length += read;
      }
    }
    if (opened.size > bytes.length || (length === bytes.length && fs.fstatSync(fd).size !== bytes.length)) {
      throw new Error("the record exceeds 64 KiB");
    }
    const decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
    const text = decoder.decode(bytes.subarray(0, length));
    const record = JSON.parse(text);
    if (record && typeof record === "object" && /\d[.eE]/.test(text)) {
      // Read numeric lexemes as strings in a second projection. JSON.parse
      // still handles escaped keys, nested objects and repeated keys itself.
      const lexemes = JSON.parse(text.replace(/"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g,
        token => token.startsWith('"') ? token : JSON.stringify(token)));
      for (const key of ["pid", "port"]) {
        if (typeof record[key] === "number" && /[.eE]/.test(lexemes[key])) {
          record[key] = new RecordedFloat(lexemes[key]);
        }
      }
    }
    return record;
  } finally {
    fs.closeSync(fd);
  }
}

function isDaemonLock(value: unknown): value is DaemonLock {
  if (!value || typeof value !== "object") {
    return false;
  }
  const candidate = value as Record<string, unknown>;
  return (
    typeof candidate.pid === "number"
    && typeof candidate.port === "number"
    && typeof candidate.project_root === "string"
    && typeof candidate.started_at === "string"
  );
}

function validateUrlOverride(value: string): ValidatedOverride {
  const raw = value.trim();
  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    throw new Error(
      "OpenPhysics engine URL override must be an http loopback URL with an explicit port."
    );
  }
  if (
    parsed.protocol !== "http:"
    || parsed.username !== ""
    || parsed.password !== ""
    || parsed.search !== ""
    || parsed.hash !== ""
    || parsed.pathname !== "/"
  ) {
    throw new Error(
      "OpenPhysics engine URL override must use http, a root path, and no credentials, query, or fragment."
    );
  }

  // Read the authority from the source spelling rather than URL.port: WHATWG
  // drops an explicitly written default port (for example :80), while the
  // contract requires an explicit port in every accepted value.
  const authority = /^http:\/\/([^/?#]+)\/?$/i.exec(raw)?.[1];
  const ipv6 = authority?.match(/^\[([^\]]+)\]:(\d+)$/);
  const ipv4 = authority?.match(/^([^:]+):(\d+)$/);
  const hostText = ipv6?.[1] ?? ipv4?.[1];
  const portText = ipv6?.[2] ?? ipv4?.[2];
  const host = canonicalLoopbackHost(hostText);
  const port = portText ? Number(portText) : Number.NaN;
  if (
    !host
    || host === "localhost"
    || urlHost(host) !== parsed.hostname
    || !Number.isInteger(port)
    || port < 1
    || port > 65535
  ) {
    throw new Error(
      "OpenPhysics engine URL override host must be an exact 127.0.0.0/8 or ::1 address with an explicit valid port."
    );
  }
  return {
    baseUrl: `http://${urlHost(host)}:${port}`,
    host,
    port,
  };
}

function canonicalLoopbackHost(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const host = value.toLowerCase();
  return host === "localhost" || host === "::1" || (host.startsWith("127.") && isIP(host) === 4)
    ? host : undefined;
}

function defaultRecordedHost(value: unknown): unknown {
  return value == null || value === "" ? "127.0.0.1" : value;
}

function recordedEngineHost(value: unknown): string | undefined {
  if (value === "0.0.0.0") return "127.0.0.1";
  if (value === "::") return "::1";
  return canonicalLoopbackHost(defaultRecordedHost(value));
}

function urlHost(host: string): string {
  return host.includes(":") ? `[${host}]` : host;
}

function canonicalProjectPath(value: string): string {
  const resolved = path.resolve(value);
  try {
    return path.normalize(fs.realpathSync.native(resolved));
  } catch {
    return path.normalize(resolved);
  }
}

/**
 * Python's `os.path.normcase`: on Windows, separators become backslashes and
 * case folds away, because the filesystem is case-insensitive but a digest is
 * not. Elsewhere the path is already canonical.
 */
function normcase(value: string): string {
  return process.platform === "win32"
    ? value.replace(/\//g, "\\").toLowerCase()
    : value;
}

/**
 * Recompute the daemon's `/health` identity digest for a root we already know.
 * `/health` is unauthenticated, so it publishes this instead of the project
 * path — a client that knows its own root can still verify identity, and
 * anything else learns nothing. Mirrors `project.project_fingerprint`.
 */
export function canonicalProjectKey(root: string): string {
  return normcase(canonicalProjectPath(root));
}

/**
 * Hash an already-canonical project key. Split from `projectFingerprint` so
 * the cross-language pin fixes the digest itself — identical on every platform
 * — rather than a literal path, which canonicalizes differently per OS.
 * Mirrors `project.fingerprint_digest`.
 */
export function fingerprintDigest(canonicalKey: string, salt: string): string {
  return createHash("sha256").update(`${salt}\0${canonicalKey}`, "utf8").digest("hex");
}

export function projectFingerprint(root: string, salt: string): string {
  return fingerprintDigest(canonicalProjectKey(root), salt);
}

/** Whether a `/health` payload identifies the daemon serving `workspaceRoot`. */
function healthServesProject(health: HealthResponse, workspaceRoot: string): boolean {
  if (typeof health.fingerprint_salt !== "string" || typeof health.project_fingerprint !== "string") {
    return false;
  }
  if (/[\uD800-\uDFFF]/u.test(health.fingerprint_salt)) return false;
  const expected = projectFingerprint(workspaceRoot, health.fingerprint_salt);
  return timingSafeCompare(health.project_fingerprint, expected);
}

async function localhostAddresses(deadline: number, signal: AbortSignal): Promise<string[]> {
  const expiry = AbortSignal.timeout(Math.max(0, Math.ceil(deadline - performance.now())));
  const active = AbortSignal.any([expiry, signal]);
  active.throwIfAborted();
  // getaddrinfo cannot be cancelled. Stop waiting on it on Stop, close, or
  // expiry. Its eventual result can no longer make an HTTP request.
  return new Promise((resolve, reject) => {
    const abort = () => reject(active.reason);
    active.addEventListener("abort", abort, { once: true });
    lookup("localhost", { all: true }).then(rows => {
      resolve(rows.map(row => row.address).filter(address => isIP(address) && canonicalLoopbackHost(address)));
    }, reject).finally(() => active.removeEventListener("abort", abort));
  });
}

function connectionRefused(error: unknown): boolean {
  if (!error || typeof error !== "object") return false;
  return ("code" in error && error.code === "ECONNREFUSED")
    || ("cause" in error && connectionRefused(error.cause))
    || (error instanceof AggregateError && error.errors.some(connectionRefused));
}

function timingSafeCompare(left: string, right: string): boolean {
  const a = Buffer.from(left, "utf8");
  const b = Buffer.from(right, "utf8");
  return a.length === b.length && timingSafeEqual(a, b);
}

function engineIdentity(record?: RecordFields | null): RecordedEngineIdentity | undefined {
  const pid = record?.pid;
  const startedAt = record?.started_at;
  if (typeof pid === "number" && Number.isSafeInteger(pid) && pid > 0 && typeof startedAt === "string"
    && /^\d{4}-\d{2}-\d{2}T/.test(startedAt) && Number.isFinite(Date.parse(startedAt))) {
    return { pid, startedAt };
  }
  return undefined;
}

function isEnginePort(port: unknown): port is number {
  return typeof port === "number" && Number.isInteger(port) && port > 0 && port <= 65535;
}

function formatError(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
