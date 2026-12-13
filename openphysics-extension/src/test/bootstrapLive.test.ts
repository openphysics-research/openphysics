import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import test from "node:test";
import assert from "node:assert/strict";
import {
  downloadFile,
  extractArchive,
  findFileRecursive,
  verifySha256,
} from "../bootstrap/download";
import { hostFromProcess, uvAssetName, uvDownloadUrl, uvTriple } from "../bootstrap/paths";
import { probeUvVersion } from "../bootstrap/uvRunner";

/**
 * Opt-in LIVE test: exercises the real uv download / checksum / extract / run
 * path against the network, which the fake-fetch engine suite cannot cover.
 * Skipped unless OPENPHYSICS_LIVE_BOOTSTRAP=1 (needs network + the committed uv
 * pins). The pinned checksum is the trust root — a real download that fails
 * verifySha256 fails the test, exactly as provisioning would refuse it.
 */

const RUN = process.env.OPENPHYSICS_LIVE_BOOTSTRAP === "1";
const REPO_ROOT = path.resolve(__dirname, "..", "..", "..");

test(
  "live: real uv downloads, matches its pinned checksum, extracts, and runs",
  { skip: RUN ? false : "set OPENPHYSICS_LIVE_BOOTSTRAP=1 to run (network)" },
  async () => {
    const pins = JSON.parse(
      fs.readFileSync(path.join(REPO_ROOT, "tools", "release", "uv-pins.json"), "utf8")
    ) as { uv_version: string; sha256: Record<string, string> };
    const host = hostFromProcess();
    const triple = uvTriple(host);
    assert.ok(triple, `unsupported host for uv: ${host.platform}/${host.arch}`);
    const expected = pins.sha256[triple];
    assert.ok(expected, `no pinned uv sha256 for ${triple}`);

    const work = fs.mkdtempSync(path.join(os.tmpdir(), "op-live-uv-"));
    try {
      const asset = path.join(work, uvAssetName(triple));
      await downloadFile(uvDownloadUrl(pins.uv_version, triple), asset);
      // Trust root: a tampered/mismatched download throws ChecksumMismatchError.
      verifySha256(asset, expected);
      const extractDir = path.join(work, "x");
      await extractArchive(asset, extractDir);
      const uvName = host.platform === "win32" ? "uv.exe" : "uv";
      const uv = findFileRecursive(extractDir, uvName);
      assert.ok(uv, "uv binary not found in the downloaded archive");
      if (host.platform !== "win32") {
        fs.chmodSync(uv, 0o755);
      }
      const version = await probeUvVersion(uv);
      assert.equal(version, pins.uv_version, "downloaded uv version != pinned version");
    } finally {
      fs.rmSync(work, { recursive: true, force: true });
    }
  }
);
