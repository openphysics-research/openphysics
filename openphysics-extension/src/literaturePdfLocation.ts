import { execFile, ExecFileOptionsWithStringEncoding } from "node:child_process";
import { lstat, realpath, stat } from "node:fs/promises";
import * as path from "node:path";
import { promisify } from "node:util";

import type { LiteratureReference } from "./literatureReferences";

type SyncTexRunner = (
  command: string, args: string[], options: ExecFileOptionsWithStringEncoding,
) => Promise<string>;

const execute = promisify(execFile);
const runSyncTex: SyncTexRunner = async (command, args, options) =>
  (await execute(command, args, options)).stdout;

/** Output writers and coarse filesystem timestamps need not finish together. */
const TIMESTAMP_TOLERANCE_MS = 2000;

function within(root: string, candidate: string): boolean {
  const relative = path.relative(root, candidate);
  return relative !== "" && relative !== ".." && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative);
}

/** Best-effort source-to-PDF lookup using only an existing sidecar beside the
 * catalog's PDF. Never compile, download, or search another output directory.
 * A failed lookup must leave ordinary PDF opening available. */
export async function literaturePdfPage(
  pdf: string,
  reference: Pick<LiteratureReference, "file" | "line">,
  run: SyncTexRunner = runSyncTex,
): Promise<number | undefined> {
  if (!reference.file || !Number.isSafeInteger(reference.line) || reference.line! < 1 || reference.line! > 2147483647) return undefined;
  if (!path.isAbsolute(pdf) || path.extname(pdf).toLowerCase() !== ".pdf") return undefined;
  // Citations conventionally name a file relative to source/. Accept the one
  // leading source/ projection prefix supported by the citation checker too.
  const file = reference.file.replace(/\\/g, "/").replace(/^source\//, "");
  if (/[\x00-\x1f\x7f]/.test(file) || path.posix.isAbsolute(file) || path.win32.isAbsolute(file) || file.split("/").includes("..")) return undefined;
  try {
    const paperRoot = await realpath(path.dirname(pdf));
    const sourceRoot = path.join(paperRoot, "source");
    // A source/ symlink to another tree must not redefine the confinement root.
    if (await realpath(sourceRoot) !== sourceRoot) return undefined;
    const source = await realpath(path.resolve(sourceRoot, file));
    if (!within(sourceRoot, source)) return undefined;
    const [pdfInfo, sourceInfo] = await Promise.all([lstat(pdf), stat(source)]);
    if (!pdfInfo.isFile() || !sourceInfo.isFile()) return undefined;
    const base = pdf.slice(0, -path.extname(pdf).length);
    const sidecars = await Promise.all([`${base}.synctex`, `${base}.synctex.gz`].map(async (sidecar) => {
      try {
        return await lstat(sidecar);
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code === "ENOENT") return undefined;
        throw error;
      }
    }));
    // Let one regular adjacent sidecar establish the mapping. A symlink must
    // not redirect the lookup, and duplicate forms leave selection/cleanup to
    // the CLI's version-specific policy, which a reader should not trigger.
    const existing = sidecars.filter((info) => info !== undefined);
    if (existing.length !== 1 || !existing[0].isFile()) return undefined;
    if (existing[0].mtimeMs + TIMESTAMP_TOLERANCE_MS < Math.max(pdfInfo.mtimeMs, sourceInfo.mtimeMs)) return undefined;
    const env = Object.fromEntries(Object.entries(process.env).filter(([name]) =>
      !/^SYNCTEX_(?:VIEWER|EDITOR|BUILD_DIRECTORY)$/i.test(name),
    ));
    const output = await run("synctex", ["view", "-i", `${reference.line}:0:${source}`, "-o", pdf], {
      encoding: "utf8", cwd: sourceRoot, env, shell: false,
      timeout: 1500, maxBuffer: 256 * 1024, windowsHide: true,
    });
    const result = /SyncTeX result begin\r?\n([\s\S]*?)SyncTeX result end/.exec(output);
    const match = result && /^Page:(\d+)\s*$/m.exec(result[1]);
    const page = match ? Number(match[1]) : NaN;
    return Number.isSafeInteger(page) && page > 0 ? page : undefined;
  } catch {
    // No executable, missing metadata, timeout, and unrecognized output all
    // mean the same thing for the caller: open the catalog PDF normally.
    return undefined;
  }
}
