import { execFile, spawn } from "node:child_process";
import * as path from "node:path";

export type LookupFailure = "indeterminate" | "unclear" | "other" | "refused" | "no_port";
export type RecordFields = Record<string, unknown>;

// JavaScript numbers do not distinguish 12345 from 12345.0. Preserve the
// spelling of a floating-point process or port field for Python's comparison.
export class RecordedFloat {
  constructor(readonly source: string) {}
}

function checkInput(record: RecordFields | null): string {
  if (!record) return "null";
  const fields: string[] = [];
  for (const key of ["pid", "port", "host", "started_at", "project_root"]) {
    const value = record[key];
    if (value !== undefined) {
      fields.push(`"${key}":${value instanceof RecordedFloat ? value.source : JSON.stringify(value)}`);
    }
  }
  return `{${fields.join(",")}}`.replace(/[^\x00-\x7f]/g,
    unit => "\\u" + unit.charCodeAt(0).toString(16).padStart(4, "0"));
}

const decisions = [
  "start", "changed", "stopping", "stopping_changed", "unresponsive", "other",
  "unreadable", "uninspectable", "off_loopback", "invalid_host", "no_port",
] as const;

export interface CheckAnswer {
  decision: typeof decisions[number];
  pid: number | null;
  port: number | null;
  host: string | null;
  started_at: string | null;
  detail?: string;
}

function readAnswer(stdout: Buffer, record: RecordFields | null): CheckAnswer {
  try {
    const text = new TextDecoder("utf-8", { fatal: true }).decode(stdout);
    const line = text.replace(/\r?\n$/, "");
    if (line !== text && !/[\r\n]/.test(line)) {
      const row = JSON.parse(line);
      if (row?.version === 1 && decisions.includes(row.decision)
        && (row.pid === null || Number.isSafeInteger(row.pid))
        && (row.port === null || Number.isSafeInteger(row.port))
        && (row.host === null || typeof row.host === "string")
        && (row.started_at === null || typeof row.started_at === "string")
        && (!["unreadable", "uninspectable"].includes(row.decision) || typeof row.detail === "string")
        && (row.decision === "changed" || matchesCheckedRecord(row, record))) {
        return row;
      }
    }
  } catch {
    // Includes an older installed module that exits successfully without a line.
  }
  throw new Error("the interpreter returned no valid version-1 decision");
}

function matchesCheckedRecord(answer: CheckAnswer, record: RecordFields | null): boolean {
  for (const key of ["pid", "port", "host", "started_at"] as const) {
    const value = record?.[key];
    const known = key === "pid" || key === "port" ? Number.isSafeInteger(value) : typeof value === "string";
    if (answer[key] !== (known ? value : null)) return false;
  }
  return true;
}

export interface EngineCheck {
  pythonPath: string;
  root: string;
  env: NodeJS.ProcessEnv;
  recordPath: string;
  record: RecordFields | null;
  outcome: LookupFailure;
  deadline: number; // monotonic expiry of the original lookup and exit wait
  signal: AbortSignal;
  appendLine: (line: string) => void;
}

// Time for the interpreter to inspect and return, even after a slow health
// request used the polling budget. Rediscovery never renews the polling budget.
const CHECK_RETURN_MS = 2_000;

export function safePathRejection(stderr: string): string | undefined {
  return /^Unknown option: -P\s*$/m.test(stderr)
    ? "the interpreter rejected -P and OpenPhysics requires Python 3.12 or newer"
    : undefined;
}

export function runEngineCheck(check: EngineCheck): Promise<CheckAnswer> {
  const { pythonPath, root, env, recordPath, outcome, deadline, signal, appendLine } = check;
  signal.throwIfAborted();
  const remaining = Math.max(0, Math.ceil(deadline - performance.now()));
  const until = performance.now() + remaining + CHECK_RETURN_MS;
  const args = ["-P", "-m", "openphysics.daemon_runtime", root, recordPath, outcome, String(Date.now() + remaining)];
  return new Promise((resolve, reject) => {
    const windows = process.platform === "win32";
    const child = spawn(pythonPath, args, { cwd: root, env, detached: !windows, windowsHide: true });
    const output: Buffer[] = [];
    const diagnostics: Buffer[] = [];
    let failure: Error | undefined;
    let closedInput: Error | undefined;
    let cancelled = false;
    const cancel = () => {
      if (cancelled) return;
      cancelled = true;
      child.stdin.destroy();
      child.stdout.destroy();
      child.stderr.destroy();
      if (!child.pid) return;
      if (windows) {
        if (child.exitCode === null && child.signalCode === null) {
          const taskkill = path.join(process.env.SystemRoot ?? "C:\\Windows", "System32", "taskkill.exe");
          execFile(taskkill, ["/PID", String(child.pid), "/T", "/F"], { windowsHide: true, timeout: 1000 },
            () => child.kill("SIGKILL"));
        }
      } else {
        // This spawn owns its process group, including an interpreter wrapper's child.
        try { process.kill(-child.pid, "SIGKILL"); } catch { child.kill("SIGKILL"); }
      }
    };
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; cancel(); }, remaining + CHECK_RETURN_MS);
    signal.addEventListener("abort", cancel, { once: true });
    for (const [stream, chunks] of [[child.stdout, output], [child.stderr, diagnostics]] as const) {
      let size = 0;
      stream.on("data", (chunk: Buffer) => {
        size += chunk.length;
        if (size <= 64 * 1024) chunks.push(chunk);
        else {
          failure = new Error("the interpreter output exceeded 64 KiB");
          cancel();
        }
      });
    }
    child.once("error", error => { failure = error; });
    child.stdin.once("error", (error: NodeJS.ErrnoException) => {
      if (error.code === "EPIPE") {
        // An interpreter can reject its arguments before reading stdin. Let
        // the bounded check collect the error it wrote to stderr.
        closedInput = error;
        return;
      }
      failure = error;
      cancel();
    });
    child.once("close", (code, exitSignal) => {
      clearTimeout(timer);
      signal.removeEventListener("abort", cancel);
      const stderr = Buffer.concat(diagnostics).toString("utf8").trimEnd();
      if (stderr) appendLine(stderr);
      try {
        signal.throwIfAborted();
        if (timedOut || performance.now() >= until) throw new Error("the process check timed out");
        if (failure) throw failure;
        const rejected = code !== 0 ? safePathRejection(stderr) : undefined;
        if (rejected) throw new Error(rejected);
        if (closedInput) throw closedInput;
        if (code !== 0) throw new Error(`the interpreter failed (${code ?? exitSignal})`);
        resolve(readAnswer(Buffer.concat(output), check.record));
      } catch (error) {
        reject(error);
      }
    });
    child.stdin.end(checkInput(check.record));
  });
}

export function checkFailed(reason: string, record: RecordFields | null): Error {
  return new Error(`OpenPhysics could not check the recorded engine${identity(record)} (${reason}). `
    + "Check openphysics.daemon.pythonPath or run OpenPhysics: Install or Update. See OpenPhysics: Show Output.");
}

export function identity(record: RecordFields | CheckAnswer | null): string {
  const fields = [];
  if (record && Number.isInteger(record.pid)) fields.push(`PID ${record.pid}`);
  if (record && Number.isInteger(record.port)) fields.push(`port ${record.port}`);
  return fields.length ? ` (${fields.join(", ")})` : "";
}

export function refusal(answer: CheckAnswer, recordPath: string, root: string, pythonPath: string): Error {
  const which = identity(answer);
  const manual = "If you own the recorded process, check that it serves this project before ending it. Once it stops, try again.";
  const windows = process.platform === "win32";
  const quote = (arg: string) => "'" + arg.replace(/'/g, windows ? "''" : "'\\''") + "'";
  const stop = `${windows ? "In PowerShell, run &" : "Run"} ${quote(pythonPath)} -P -m openphysics.cli daemon stop --project-root ${quote(root)}. `
    + "If that fails and you own the process, check that it serves this project before ending it. Once it stops, try again.";
  switch (answer.decision) {
    case "stopping": return new Error(`This project's engine${which} refused the connection and may be shutting down. Try again in a moment. ${stop}`);
    case "unresponsive": return new Error(`The recorded engine${which} did not answer for this project. ${stop}`);
    case "other": return new Error(`Another project answered at the recorded engine's port${which}. ${manual}`);
    case "no_port": return new Error(`The engine record${which} has no usable port. ${manual}`);
    case "invalid_host": return new Error(`The engine record${which} has an invalid host. ${manual}`);
    case "off_loopback": return new Error(`The engine record${which} names host ${answer.host}. OpenPhysics sent no request there. Check which process serves this project on that host. If you own it, stop it where it runs, then try again.`);
    case "stopping_changed": return new Error(`The engine${which} is still running after its record changed. ${manual}`);
    case "unreadable": return new Error(`OpenPhysics could not read ${recordPath}${which} (${answer.detail}). Check which process serves this project before stopping it.`);
    case "uninspectable": return new Error(`OpenPhysics could not verify the ${answer.detail} of the recorded process${which}. Check which process serves this project before stopping it.`);
    default: throw new TypeError(answer.decision);
  }
}
