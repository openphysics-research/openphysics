import * as fs from "node:fs";
import * as path from "node:path";
import { sha256File } from "./download";
import type { BundledPayload } from "./manifest";
import {
  nativeLayoutTarget,
  venvNativeLayout,
  venvWasmLayoutBinary,
  venvWasmLayoutModule,
  type PlatformLike,
} from "./paths";
import { runCommand, runWithScanRetry, type RunOptions } from "./uvRunner";

/** Read-only health check. A matching wheel version alone cannot identify a
 *  same-version rebuild or a missing/corrupt native executable. */
export function nativeLayoutProblem(
  payload: BundledPayload,
  venvDir: string,
  host: PlatformLike,
): string | undefined {
  if (payload.manifest.wasm_layout) {
    const wasmProblem = wasmLayoutProblem(payload, venvDir);
    if (wasmProblem) return wasmProblem;
  }
  const expected = payload.manifest.native_layout;
  if (!expected) {
    return undefined;
  }
  const executable = venvNativeLayout(venvDir, host);
  if (payload.manifest.wasm_layout && (
    expected.target !== nativeLayoutTarget(host) || !fs.existsSync(executable)
  )) return undefined;
  try {
    if (!fs.statSync(executable).isFile()) {
      return "native layout executable is missing";
    }
    const receipt = JSON.parse(fs.readFileSync(path.join(venvDir, "native", "manifest.json"), "utf8"));
    if (receipt?.target !== expected.target || receipt?.sha256?.toLowerCase() !== expected.sha256.toLowerCase()) {
      return "native layout installation does not match this extension's payload";
    }
    const licenseProblem = installedLicenseProblem(payload.nativeLicenseFiles, path.dirname(executable), receipt);
    if (licenseProblem) return licenseProblem;
    if (sha256File(executable).toLowerCase() !== expected.sha256.toLowerCase()) {
      return "native layout executable checksum does not match this extension's payload";
    }
    if (host.platform !== "win32" && !payload.manifest.wasm_layout) {
      fs.accessSync(executable, fs.constants.X_OK);
    }
    return undefined;
  } catch {
    return "native layout executable or its installation receipt is missing or unreadable";
  }
}

/** A packaged Wasm fallback is a required, integrity-checked part of the
 *  environment because it is what keeps layout available when native launch
 *  is blocked by the host. */
export function wasmLayoutProblem(payload: BundledPayload, venvDir: string): string | undefined {
  const expected = payload.manifest.wasm_layout;
  if (!expected) {
    return undefined;
  }
  const modulePath = venvWasmLayoutModule(venvDir);
  const binaryPath = venvWasmLayoutBinary(venvDir);
  const receiptPath = path.join(path.dirname(modulePath), "manifest.json");
  try {
    if (!fs.statSync(modulePath).isFile() || !fs.statSync(binaryPath).isFile()) {
      return "Wasm layout module or binary is missing";
    }
    const receipt = JSON.parse(fs.readFileSync(receiptPath, "utf8"));
    for (const field of ["module", "binary"] as const) {
      if (
        receipt?.[field]?.file !== expected[field].file
        || receipt?.[field]?.sha256 !== expected[field].sha256
      ) {
        return "Wasm layout installation does not match this extension's payload";
      }
    }
    const licenseProblem = installedLicenseProblem(payload.wasmLicenseFiles, path.dirname(modulePath), receipt);
    if (licenseProblem) return licenseProblem;
    if (sha256File(modulePath).toLowerCase() !== expected.module.sha256.toLowerCase()) {
      return "Wasm layout module checksum does not match this extension's payload";
    }
    if (sha256File(binaryPath).toLowerCase() !== expected.binary.sha256.toLowerCase()) {
      return "Wasm layout binary checksum does not match this extension's payload";
    }
    return undefined;
  } catch {
    return "Wasm layout files or their installation receipt are missing or unreadable";
  }
}

/** Copy declared layout runtimes into the private staging environment. Native-
 *  only releases probe the executable before the existing venv swap can
 *  publish its bytes; Wasm releases defer native selection to runtime. */
export async function stageNativeLayout(
  payload: BundledPayload,
  venvDir: string,
  host: PlatformLike,
  options: Pick<RunOptions, "spawnImpl" | "signal" | "onLine">,
): Promise<void> {
  stageWasmLayout(payload, venvDir);
  const native = payload.manifest.native_layout;
  if (!native) {
    return;
  }
  if (!payload.nativeLayoutPath) {
    throw new Error("bundled native layout executable is missing");
  }
  if (native.target !== nativeLayoutTarget(host)) {
    if (!payload.manifest.wasm_layout) {
      throw new Error(`native layout target ${native.target} is unsupported on this host (${nativeLayoutTarget(host)})`);
    }
    if (sha256File(payload.nativeLayoutPath).toLowerCase() !== native.sha256.toLowerCase()) {
      throw new Error("bundled native layout checksum mismatch; the environment was not activated");
    }
    return;
  }
  const executable = venvNativeLayout(venvDir, host);
  const nativeDir = path.dirname(executable);
  fs.mkdirSync(nativeDir, { recursive: true });
  fs.copyFileSync(payload.nativeLayoutPath, executable);
  if (sha256File(executable).toLowerCase() !== native.sha256.toLowerCase()) {
    throw new Error("staged native layout checksum mismatch; the environment was not activated");
  }
  if (host.platform !== "win32") {
    fs.chmodSync(executable, 0o755);
  }
  stageLicenseFiles(payload.nativeLicenseFiles, nativeDir);
  // When Wasm is present, native startup is a runtime-selection decision made
  // under the layout execution gate. An install-time launch failure must not
  // prevent the fallback from being installed.
  if (payload.manifest.wasm_layout) {
    const receipt: Record<string, unknown> = {
      target: native.target,
      sha256: native.sha256.toLowerCase(),
    };
    addLicenseReceipt(receipt, payload.nativeLicenseFiles);
    fs.writeFileSync(path.join(nativeDir, "manifest.json"), JSON.stringify(receipt, null, 2) + "\n", "utf8");
    return;
  }
  const request = path.join(nativeDir, ".verify-request");
  try {
    const result = await runWithScanRetry(() => runCommand(executable, ["defaults", request], {
      ...options,
      cwd: venvDir,
      timeoutMs: 30_000,
    }));
    if (result.code !== 0) {
      throw new Error(`native layout verification failed (exit ${result.code}): ${result.stderr.slice(0, 400)}`);
    }
    const bytes = fs.readFileSync(request);
    if (bytes.length < 16 || bytes.subarray(0, 8).toString("ascii") !== "OPINPUT2"
      || bytes.readUInt32LE(8) !== 3 || bytes.readUInt32LE(12) !== 0) {
      throw new Error("native layout verification did not produce a version-3 request");
    }
  } finally {
    fs.rmSync(request, { force: true });
  }
  const receipt: Record<string, unknown> = {
    target: native.target,
    sha256: native.sha256.toLowerCase(),
  };
  addLicenseReceipt(receipt, payload.nativeLicenseFiles);
  fs.writeFileSync(path.join(nativeDir, "manifest.json"), JSON.stringify(receipt, null, 2) + "\n", "utf8");
}

function stageWasmLayout(payload: BundledPayload, venvDir: string): void {
  const expected = payload.manifest.wasm_layout;
  if (!expected) {
    return;
  }
  if (!payload.wasmModulePath || !payload.wasmBinaryPath) {
    throw new Error("bundled Wasm layout module or binary is missing");
  }
  const modulePath = venvWasmLayoutModule(venvDir);
  const binaryPath = venvWasmLayoutBinary(venvDir);
  const wasmDir = path.dirname(modulePath);
  fs.mkdirSync(wasmDir, { recursive: true });
  fs.copyFileSync(payload.wasmModulePath, modulePath);
  fs.copyFileSync(payload.wasmBinaryPath, binaryPath);
  if (
    sha256File(modulePath).toLowerCase() !== expected.module.sha256.toLowerCase()
    || sha256File(binaryPath).toLowerCase() !== expected.binary.sha256.toLowerCase()
  ) {
    throw new Error("staged Wasm layout checksum mismatch; the environment was not activated");
  }
  stageLicenseFiles(payload.wasmLicenseFiles, wasmDir);
  const receipt: Record<string, unknown> = {
    module: { file: expected.module.file, sha256: expected.module.sha256 },
    binary: { file: expected.binary.file, sha256: expected.binary.sha256 },
  };
  addLicenseReceipt(receipt, payload.wasmLicenseFiles);
  fs.writeFileSync(path.join(wasmDir, "manifest.json"), JSON.stringify(receipt, null, 2) + "\n", "utf8");
}

function licenseReceipt(files: BundledPayload["nativeLicenseFiles"]): Array<{ file: string; sha256: string }> {
  return files.map(({ file, sha256 }) => ({ file, sha256 }));
}

function addLicenseReceipt(receipt: Record<string, unknown>, files: BundledPayload["nativeLicenseFiles"]): void {
  if (files.length) {
    receipt.licenses = licenseReceipt(files);
  }
}

function stageLicenseFiles(files: BundledPayload["nativeLicenseFiles"], destinationDir: string): void {
  for (const { file, sourcePath, sha256 } of files) {
    if (path.basename(file) !== file || file.includes("/") || file.includes("\\")) {
      throw new Error(`bundled runtime notice has an invalid filename: ${file}`);
    }
    const destination = path.join(destinationDir, file);
    fs.copyFileSync(sourcePath, destination);
    if (sha256File(destination).toLowerCase() !== sha256.toLowerCase()) {
      throw new Error(`staged runtime notice checksum mismatch: ${file}; the environment was not activated`);
    }
  }
}

function installedLicenseProblem(
  expected: BundledPayload["nativeLicenseFiles"],
  installedDir: string,
  receipt: unknown,
): string | undefined {
  if (!expected.length) {
    return undefined;
  }
  const recorded = (receipt as { licenses?: unknown } | null)?.licenses;
  if (!Array.isArray(recorded) || recorded.length !== expected.length) {
    return "runtime license installation does not match this extension's payload";
  }
  for (const [index, license] of expected.entries()) {
    const item = recorded[index] as { file?: unknown; sha256?: unknown } | undefined;
    if (item?.file !== license.file || item?.sha256 !== license.sha256) {
      return "runtime license installation does not match this extension's payload";
    }
    try {
      const installedPath = path.join(installedDir, license.file);
      if (!fs.statSync(installedPath).isFile()
        || sha256File(installedPath).toLowerCase() !== license.sha256.toLowerCase()) {
        return `installed runtime notice checksum does not match this extension's payload: ${license.file}`;
      }
    } catch {
      return `installed runtime notice is missing or unreadable: ${license.file}`;
    }
  }
  return undefined;
}
