import * as crypto from "node:crypto";
import * as fs from "node:fs";
import * as path from "node:path";
import { runCommand, type SpawnLike } from "./uvRunner";

/** Download to a temp sibling then rename — never a half-written target. */
export async function downloadFile(
  url: string,
  dest: string,
  fetchImpl: typeof fetch = fetch,
  signal?: AbortSignal
): Promise<void> {
  const response = await fetchImpl(url, { redirect: "follow", signal });
  if (!response.ok) {
    throw new Error(`download failed: HTTP ${response.status} for ${url}`);
  }
  const bytes = Buffer.from(await response.arrayBuffer());
  fs.mkdirSync(path.dirname(dest), { recursive: true });
  const temp = `${dest}.tmp-${process.pid}`;
  fs.writeFileSync(temp, bytes);
  fs.renameSync(temp, dest);
}

export function sha256File(file: string): string {
  return crypto.createHash("sha256").update(fs.readFileSync(file)).digest("hex");
}

export class ChecksumMismatchError extends Error {
  constructor(file: string, expected: string, actual: string) {
    super(
      `checksum mismatch for ${path.basename(file)}: expected ${expected}, got ${actual}. `
        + "The download was discarded; retry, or check your network path."
    );
    this.name = "ChecksumMismatchError";
  }
}

/** Verify against the manifest pin (the trust root); delete on mismatch. */
export function verifySha256(file: string, expected: string): void {
  const actual = sha256File(file);
  if (actual.toLowerCase() !== expected.toLowerCase()) {
    fs.rmSync(file, { force: true });
    throw new ChecksumMismatchError(file, expected, actual);
  }
}

/**
 * Extract an archive with the system `tar`: GNU tar auto-detects gzip;
 * bsdtar (macOS, Windows 10+) additionally auto-detects zip — so one
 * invocation covers uv's `.tar.gz` and `.zip` assets on every target OS.
 */
export async function extractArchive(
  archive: string,
  destDir: string,
  spawnImpl?: SpawnLike,
  signal?: AbortSignal
): Promise<void> {
  fs.mkdirSync(destDir, { recursive: true });
  const result = await runCommand("tar", ["-xf", archive, "-C", destDir], { spawnImpl, signal });
  if (result.code !== 0) {
    throw new Error(`tar extraction failed (exit ${result.code}): ${result.stderr.slice(0, 400)}`);
  }
}

/** Locate a file by name anywhere under `root` (uv archives nest the binary
 *  under `uv-<triple>/` in tarballs but not in zips). */
export function findFileRecursive(root: string, name: string): string | undefined {
  const queue = [root];
  while (queue.length > 0) {
    const dir = queue.shift() as string;
    let entries: fs.Dirent[];
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      const full = path.join(dir, entry.name);
      if (entry.isFile() && entry.name === name) {
        return full;
      }
      if (entry.isDirectory()) {
        queue.push(full);
      }
    }
  }
  return undefined;
}
