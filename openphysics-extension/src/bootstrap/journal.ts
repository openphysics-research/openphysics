import * as fs from "node:fs";
import * as path from "node:path";

/**
 * The provision journal (`<backend home>/state.json`).
 *
 * Written by this bootstrap after every completed step; read on activation
 * (version comparison) and by the Python side (`oscompat.apphome` reads
 * `uv_path` so `resolve_uv` finds the same uv the bootstrap chose). Schema
 * changes must stay tolerant on both sides: a missing or malformed journal
 * degrades to "not provisioned", never to an exception.
 */

export type UvProvenance = "system" | "managed";

export const PROVISION_STEPS = [
  "preflight",
  "resolve-uv",
  "install-python",
  "create-venv",
  "install-wheel",
  "verify-swap",
] as const;
export type ProvisionStep = (typeof PROVISION_STEPS)[number];

export interface BackendState {
  schema: 1;
  /** Version of the openphysics wheel installed in the live venv. */
  wheel_version?: string;
  python_version?: string;
  /** Resolved CPython patch actually provisioned (informational). */
  python_resolved?: string;
  /** The architecture the provisioned interpreter runs as, and the
   *  architecture of the machine it runs on, as the verified selfcheck
   *  reported them. A disagreement is a translated build. */
  python_machine?: string;
  hardware_architecture?: string;
  uv_path?: string;
  uv_version?: string;
  uv_provenance?: UvProvenance;
  /** Step currently in flight (written before the step runs); absent once a
   *  provision run fully succeeds. */
  in_progress_step?: ProvisionStep;
  /** Version the in-progress run was provisioning (resume/diagnostics). */
  in_progress_version?: string;
  last_verified_at?: string;
}

export function readJournal(stateFile: string): BackendState | undefined {
  let raw: string;
  try {
    raw = fs.readFileSync(stateFile, "utf8");
  } catch {
    return undefined;
  }
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      return parsed as BackendState;
    }
  } catch {
    return undefined;
  }
  return undefined;
}

/** Atomic write (temp file + rename) so a crash never leaves a torn journal. */
export function writeJournal(stateFile: string, state: BackendState): void {
  fs.mkdirSync(path.dirname(stateFile), { recursive: true });
  const temp = `${stateFile}.tmp-${process.pid}`;
  fs.writeFileSync(temp, JSON.stringify(state, null, 2) + "\n", "utf8");
  fs.renameSync(temp, stateFile);
}
