import * as fs from "fs";
import * as path from "path";

export type AuthoringMode = "authoring" | "preview";

export const MARKER_DIR_NAME = ".openphysics-marker";
const MARKER_RELATIVE_PATH = path.join(MARKER_DIR_NAME, "marker.json");
const EXPECTED_KIND = "openphysics-source-root";

/**
 * The daemon's lock location in authoring mode. Mirror of Python
 * ``authoring_mode.authoring_daemon_lock_path``: the daemon publishes its lock
 * under the marker dir (not ``.openphysics/``), so the extension must read the
 * same path to reconnect to a running authoring daemon instead of spawning a
 * duplicate.
 */
export function authoringDaemonLockPath(root: string): string {
  return path.join(root, MARKER_DIR_NAME, "daemon.json");
}

export function detectAuthoringModeFromPath(rootPath: string | undefined): AuthoringMode {
  if (!rootPath) {
    return "preview";
  }
  const markerPath = path.join(rootPath, MARKER_RELATIVE_PATH);
  let raw: string;
  try {
    raw = fs.readFileSync(markerPath, "utf8");
  } catch {
    return "preview";
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return "preview";
  }
  if (typeof parsed !== "object" || parsed === null) {
    return "preview";
  }
  const kind = (parsed as { kind?: unknown }).kind;
  return kind === EXPECTED_KIND ? "authoring" : "preview";
}
