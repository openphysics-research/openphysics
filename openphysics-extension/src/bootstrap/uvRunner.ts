import { spawn } from "node:child_process";
import type { BackendLayout } from "./paths";

export type SpawnLike = typeof spawn;

export interface RunResult {
  code: number;
  stdout: string;
  stderr: string;
}

export interface RunOptions {
  env?: Record<string, string | undefined>;
  cwd?: string;
  spawnImpl?: SpawnLike;
  onLine?: (line: string) => void;
  timeoutMs?: number;
  /** Abort the child (SIGTERM) and reject with CommandCancelledError. */
  signal?: AbortSignal;
}

/** Raised when a run is aborted via its `signal` (user-cancelled setup). */
export class CommandCancelledError extends Error {
  constructor(file: string) {
    super(`${file} was cancelled`);
    this.name = "CommandCancelledError";
  }
}

export function isCancellation(error: unknown): boolean {
  return error instanceof CommandCancelledError;
}

/** Spawn without a shell (paths with spaces stay intact), capture output,
 *  stream lines to the progress log. Honors a timeout and an abort signal;
 *  both kill the child and reject (the latter with CommandCancelledError). */
export function runCommand(file: string, args: string[], options: RunOptions = {}): Promise<RunResult> {
  const spawnImpl = options.spawnImpl ?? spawn;
  return new Promise((resolve, reject) => {
    if (options.signal?.aborted) {
      reject(new CommandCancelledError(file));
      return;
    }
    const child = spawnImpl(file, args, {
      cwd: options.cwd,
      env: { ...process.env, ...options.env },
    });
    let stdout = "";
    let stderr = "";
    let settled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const finish = (act: () => void) => {
      if (settled) {
        return;
      }
      settled = true;
      if (timer) {
        clearTimeout(timer);
      }
      if (options.signal) {
        options.signal.removeEventListener("abort", onAbort);
      }
      act();
    };
    function onAbort(): void {
      finish(() => {
        child.kill();
        reject(new CommandCancelledError(file));
      });
    }
    timer = options.timeoutMs
      ? setTimeout(
          () =>
            finish(() => {
              child.kill();
              reject(new Error(`${file} timed out after ${options.timeoutMs} ms`));
            }),
          options.timeoutMs
        )
      : undefined;
    options.signal?.addEventListener("abort", onAbort);
    const emitLines = (chunk: unknown) => {
      if (options.onLine) {
        for (const line of String(chunk).split(/\r?\n/)) {
          if (line.trim()) {
            options.onLine(line.trimEnd());
          }
        }
      }
    };
    child.stdout?.on("data", (chunk: unknown) => {
      stdout += String(chunk);
      emitLines(chunk);
    });
    child.stderr?.on("data", (chunk: unknown) => {
      stderr += String(chunk);
      emitLines(chunk);
    });
    child.on("error", (error: Error) => finish(() => reject(error)));
    child.on("close", (code: number | null) =>
      finish(() => resolve({ code: code ?? -1, stdout, stderr }))
    );
  });
}

/** Retry wrapper for freshly written executables: antivirus scanners hold
 *  EPERM/EBUSY/EACCES locks for a moment after the write. */
export async function runWithScanRetry(
  run: () => Promise<RunResult>,
  attempts = 5,
  baseDelayMs = 400
): Promise<RunResult> {
  let lastError: unknown;
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    try {
      return await run();
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code !== "EPERM" && code !== "EBUSY" && code !== "EACCES" && code !== "ETXTBSY") {
        throw error;
      }
      lastError = error;
      await new Promise((r) => setTimeout(r, baseDelayMs * 2 ** attempt));
    }
  }
  throw new Error(
    `executable stayed locked after ${attempts} attempts (antivirus scan?): ${String(lastError)}`
  );
}

/**
 * Containment env for every uv invocation: all uv state lives inside the
 * backend home; user-level uv config cannot skew provisioning; the
 * provisioned CPython is always the uv-managed one; and no interpreter shim is
 * linked into the user's bin directory (`uv python install` writes
 * `python3.<minor>` into `~/.local/bin` by default, which the install contract
 * forbids). The Python twin is `oscompat.apphome.containment_env`.
 */
export function uvEnv(layout: BackendLayout): Record<string, string> {
  return {
    UV_PYTHON_INSTALL_DIR: layout.pythonInstallDir,
    UV_CACHE_DIR: layout.cacheDir,
    UV_NO_CONFIG: "1",
    UV_PYTHON_PREFERENCE: "only-managed",
    UV_PYTHON_INSTALL_BIN: "0",
  };
}

/**
 * Windows keeps imported native modules memory-mapped. uv's Windows default
 * hard-links cached package files into each environment, so a daemon running
 * from `venv` can otherwise prevent deletion of the same file through a
 * `venv.staging` or `venv.prev` hard-link. Give each Windows environment its
 * own package files; POSIX platforms retain uv's efficient default.
 */
export function venvInstallEnv(platform: string): Record<string, string> {
  return platform === "win32" ? { UV_LINK_MODE: "copy" } : {};
}

export function runUv(
  uvPath: string,
  args: string[],
  layout: BackendLayout,
  options: RunOptions = {}
): Promise<RunResult> {
  return runCommand(uvPath, args, { ...options, env: { ...uvEnv(layout), ...options.env } });
}

/** What one uv binary reports about itself. */
export interface UvVersionProbe {
  version: string;
  /** The build's own target triple, when its version line names one. */
  triple?: string;
}

/** The Rust target triples uv publishes builds for. */
const UV_TARGET_TRIPLE =
  /^[A-Za-z0-9_]+-(?:unknown-linux-(?:gnu|musl)|apple-darwin|pc-windows-(?:msvc|gnullvm))$/;

/**
 * `uv --version` → `{version, triple}`, or undefined when unrunnable or
 * unparsable. The line reads `uv 0.11.26 (<commit> <date> <triple>)`; the
 * triple is what says which architecture the binary itself is, which
 * `uv --version` is the only cheap way to ask. A build whose line carries none
 * reports no triple rather than a guess.
 */
export async function probeUvVersion(
  uvPath: string,
  options: RunOptions = {}
): Promise<UvVersionProbe | undefined> {
  try {
    const result = await runCommand(uvPath, ["--version"], { ...options, timeoutMs: options.timeoutMs ?? 15000 });
    if (result.code !== 0) {
      return undefined;
    }
    const match = /\buv\s+(\d+\.\d+\.\d+)/.exec(result.stdout);
    if (!match) {
      return undefined;
    }
    const detail = /\(([^)]*)\)/.exec(result.stdout);
    const triple = (detail ? detail[1].trim().split(/\s+/) : []).find((token) =>
      UV_TARGET_TRIPLE.test(token)
    );
    return { version: match[1], triple };
  } catch {
    return undefined;
  }
}

/** Numeric-triple comparison: -1 | 0 | 1. Non-numeric segments compare as 0. */
export function compareVersions(left: string, right: string): number {
  const parse = (value: string) =>
    value
      .replace(/^v/, "")
      .split(".")
      .map((segment) => Number.parseInt(segment, 10) || 0);
  const a = parse(left);
  const b = parse(right);
  for (let i = 0; i < Math.max(a.length, b.length); i += 1) {
    const delta = (a[i] ?? 0) - (b[i] ?? 0);
    if (delta !== 0) {
      return delta < 0 ? -1 : 1;
    }
  }
  return 0;
}

export function versionAtLeast(value: string, floor: string): boolean {
  return compareVersions(value, floor) >= 0;
}
