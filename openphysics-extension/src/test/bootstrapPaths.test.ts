import * as fs from "node:fs";
import * as path from "node:path";
import test from "node:test";
import assert from "node:assert/strict";
import { tmpDir, writeBundledPayload } from "./backendFixture";
import {
  backendLayout,
  defaultBackendHome,
  hardwareArchitecture,
  nativeLayoutTarget,
  pythonRequest,
  resolveBackendHome,
  uvAssetName,
  uvTriple,
  venvPython,
  venvNativeLayout,
  venvWasmLayoutBinary,
  venvWasmLayoutModule,
  type HardwareProbe,
  type PlatformLike,
} from "../bootstrap/paths";
import { readJournal, writeJournal } from "../bootstrap/journal";
import { sha256File } from "../bootstrap/download";
import {
  MissingBundledPayloadError,
  readBundledPayload,
} from "../bootstrap/manifest";
import {
  acquireBootstrapLock,
  BootstrapLockHeldError,
  BootstrapLockUnavailableError,
  isLockHeld,
} from "../bootstrap/lock";
import { compareVersions, venvInstallEnv, versionAtLeast } from "../bootstrap/uvRunner";

function host(overrides: Partial<PlatformLike>): PlatformLike {
  return { platform: "linux", arch: "x64", env: {}, homedir: "/home/u", ...overrides };
}

test("default backend home follows platform data roots", () => {
  assert.equal(
    defaultBackendHome(host({ platform: "win32", env: { LOCALAPPDATA: "C:\\Users\\u\\AppData\\Local" }, homedir: "C:\\Users\\u" })),
    path.join("C:\\Users\\u\\AppData\\Local", "openphysics")
  );
  assert.equal(
    defaultBackendHome(host({ platform: "darwin", homedir: "/Users/u" })),
    "/Users/u/Library/Application Support/openphysics"
  );
  assert.equal(
    defaultBackendHome(host({ env: { XDG_DATA_HOME: "/data" } })),
    "/data/openphysics"
  );
  assert.equal(defaultBackendHome(host({})), "/home/u/.local/share/openphysics");
});

test("platform roots expand from the selected home and skip relative entries", () => {
  assert.equal(defaultBackendHome(host({
    env: { HOME: "/selected", XDG_DATA_HOME: "~/data" },
  })), path.join("/selected", "data", "openphysics"));
  assert.equal(defaultBackendHome(host({
    env: { HOME: "", XDG_DATA_HOME: "~/data" },
  })), path.join("/home/u", "data", "openphysics"));
  assert.equal(defaultBackendHome(host({
    env: { HOME: "relative", XDG_DATA_HOME: "relative" },
  })), path.join("/home/u", ".local", "share", "openphysics"));
  assert.equal(defaultBackendHome(host({
    platform: "win32",
    env: { USERPROFILE: "C:/Users/u", LOCALAPPDATA: "relative", APPDATA: "~/roaming" },
  })), path.join("C:/Users/u", "roaming", "openphysics"));
  assert.equal(defaultBackendHome(host({
    platform: "win32",
    homedir: "C:/Users/u",
  })), path.join("C:/Users/u", "AppData", "Roaming", "openphysics"));
});

test("env override wins home resolution", () => {
  const resolved = resolveBackendHome(host({ env: { OPENPHYSICS_BACKEND_HOME: "/custom/spot" } }));
  assert.equal(resolved, path.resolve("/custom/spot"));
});

test("layout and interpreter paths per platform", () => {
  const posix = backendLayout("/h/openphysics", host({}));
  assert.equal(posix.uvExecutable, "/h/openphysics/bin/uv");
  assert.equal(posix.stagingVenvDir, "/h/openphysics/venv.staging");
  assert.equal(venvPython(posix.venvDir, host({})), "/h/openphysics/venv/bin/python");
  const win = host({ platform: "win32" });
  const winLayout = backendLayout("C:\\o", win);
  assert.equal(path.basename(winLayout.uvExecutable), "uv.exe");
  assert.ok(venvPython(winLayout.venvDir, win).endsWith(path.join("Scripts", "python.exe")));
  assert.equal(venvNativeLayout(posix.venvDir, host({})), "/h/openphysics/venv/native/layout-native");
  assert.equal(path.basename(venvNativeLayout(winLayout.venvDir, win)), "layout-native.exe");
});

test("native layout target names follow OS and hardware architecture", () => {
  assert.equal(nativeLayoutTarget(host({})), "linux-x64");
  assert.equal(nativeLayoutTarget(host({ arch: "arm64" })), "linux-arm64");
  assert.equal(nativeLayoutTarget(host({ platform: "darwin", arch: "x64", probe: { sysctl: () => "1" } })), "darwin-arm64");
  assert.equal(nativeLayoutTarget(host({ platform: "win32", arch: "x64", env: { PROCESSOR_ARCHITEW6432: "ARM64" } })), "win32-arm64");
  assert.equal(nativeLayoutTarget(host({ platform: "freebsd" })), undefined);
  assert.equal(nativeLayoutTarget(host({ arch: "mips" })), undefined);
});

test("uv triples and asset names", () => {
  assert.equal(uvTriple(host({})), "x86_64-unknown-linux-gnu");
  assert.equal(uvTriple(host({ platform: "darwin", arch: "arm64" })), "aarch64-apple-darwin");
  assert.equal(uvTriple(host({ platform: "win32" })), "x86_64-pc-windows-msvc");
  assert.equal(uvTriple(host({ arch: "mips" })), undefined);
  assert.equal(uvAssetName("x86_64-pc-windows-msvc"), "uv-x86_64-pc-windows-msvc.zip");
  assert.equal(uvAssetName("x86_64-unknown-linux-gnu"), "uv-x86_64-unknown-linux-gnu.tar.gz");
});

/** A `sysctl` that answers as Apple Silicon does — inside a translated
 *  process too, which is the whole point of reading it. */
const appleSilicon: HardwareProbe = {
  sysctl: (name) => (name === "hw.optional.arm64" ? "1" : undefined),
};
const noSysctl: HardwareProbe = { sysctl: () => undefined };

test("the hardware architecture is the machine's, not the process's", () => {
  // Linux: no ubiquitous user-mode translation, and inside an amd64 container
  // on an arm64 host the whole userland is amd64 — the process view is right.
  assert.equal(hardwareArchitecture(host({})), "x86_64");
  assert.equal(hardwareArchitecture(host({ arch: "arm64" })), "aarch64");

  // macOS: an x64 process on Apple Silicon runs under Rosetta. `process.arch`
  // says x64 and is not evidence; the sysctl reading sees through Rosetta.
  const mac = (arch: string) => host({ platform: "darwin", arch });
  assert.equal(hardwareArchitecture(mac("x64"), appleSilicon), "aarch64");
  assert.equal(hardwareArchitecture(mac("x64"), noSysctl), "x86_64");
  assert.equal(hardwareArchitecture(mac("arm64"), appleSilicon), "aarch64");

  // Windows: an x64 process on ARM64 Windows reports AMD64 and names the
  // native architecture in PROCESSOR_ARCHITEW6432.
  const win = (env: Record<string, string>) => host({ platform: "win32", arch: "x64", env });
  assert.equal(
    hardwareArchitecture(win({ PROCESSOR_ARCHITECTURE: "AMD64", PROCESSOR_ARCHITEW6432: "ARM64" })),
    "aarch64"
  );
  assert.equal(hardwareArchitecture(win({ PROCESSOR_ARCHITECTURE: "AMD64" })), "x86_64");
  assert.equal(hardwareArchitecture(win({ PROCESSOR_ARCHITECTURE: "ARM64" })), "aarch64");

  // Fail closed on a family the pinned set does not carry.
  assert.equal(hardwareArchitecture(host({ arch: "mips" })), undefined);

  // The triple follows the hardware, so a translated extension host still
  // downloads the native uv.
  assert.equal(uvTriple({ ...mac("x64"), probe: appleSilicon }), "aarch64-apple-darwin");
  assert.equal(
    uvTriple(win({ PROCESSOR_ARCHITECTURE: "AMD64", PROCESSOR_ARCHITEW6432: "ARM64" })),
    "aarch64-pc-windows-msvc"
  );
});

test("the interpreter request names one CPython build per platform and hardware", () => {
  assert.equal(pythonRequest("3.12", host({})), "cpython-3.12-linux-x86_64-gnu");
  assert.equal(pythonRequest("3.12", host({ arch: "arm64" })), "cpython-3.12-linux-aarch64-gnu");
  assert.equal(
    pythonRequest("3.12", { ...host({ platform: "darwin", arch: "x64" }), probe: noSysctl }),
    "cpython-3.12-macos-x86_64-none"
  );
  assert.equal(
    pythonRequest("3.12", { ...host({ platform: "darwin", arch: "arm64" }), probe: noSysctl }),
    "cpython-3.12-macos-aarch64-none"
  );
  // Translated on both OSes: the request names the hardware.
  assert.equal(
    pythonRequest("3.12", { ...host({ platform: "darwin", arch: "x64" }), probe: appleSilicon }),
    "cpython-3.12-macos-aarch64-none"
  );
  assert.equal(
    pythonRequest("3.12", host({
      platform: "win32",
      arch: "x64",
      env: { PROCESSOR_ARCHITECTURE: "AMD64", PROCESSOR_ARCHITEW6432: "ARM64" },
    })),
    "cpython-3.12-windows-aarch64-none"
  );
  assert.equal(
    pythonRequest("3.12", host({ platform: "win32", env: { PROCESSOR_ARCHITECTURE: "AMD64" } })),
    "cpython-3.12-windows-x86_64-none"
  );
  assert.equal(pythonRequest("3.12", host({ arch: "mips" })), undefined);
  assert.equal(pythonRequest("3.12", host({ platform: "freebsd" })), undefined);
});

test("Windows venv installs copy package files instead of sharing cache hardlinks", () => {
  assert.deepEqual(venvInstallEnv("win32"), { UV_LINK_MODE: "copy" });
  assert.deepEqual(venvInstallEnv("linux"), {});
  assert.deepEqual(venvInstallEnv("darwin"), {});
});

test("Wasm runtime files use fixed names inside each venv", () => {
  assert.equal(venvWasmLayoutModule("/h/openphysics/venv"), "/h/openphysics/venv/wasm/layout.cjs");
  assert.equal(venvWasmLayoutBinary("/h/openphysics/venv"), "/h/openphysics/venv/wasm/layout.wasm");
});

test("journal round-trips atomically and tolerates junk", () => {
  const dir = tmpDir("op-journal-");
  const file = path.join(dir, "state.json");
  assert.equal(readJournal(file), undefined);
  writeJournal(file, { schema: 1, wheel_version: "1.2.3" });
  assert.equal(readJournal(file)?.wheel_version, "1.2.3");
  fs.writeFileSync(file, "{broken");
  assert.equal(readJournal(file), undefined);
  fs.writeFileSync(file, "[1,2]");
  assert.equal(readJournal(file), undefined);
});

test("bundled payload validation fails clearly for dev builds", () => {
  const dir = tmpDir("op-manifest-");
  assert.throws(() => readBundledPayload(dir), MissingBundledPayloadError);
  const bundled = path.join(dir, "bundled");
  fs.mkdirSync(bundled);
  fs.writeFileSync(
    path.join(bundled, "manifest.json"),
    JSON.stringify({
      version: "1.0.0",
      wheel: "w.whl",
      requirements_lock: "r.txt",
      python_version: "3.12",
      uv: { version: "0.1.0", min_version: "0.1.0", sha256: { t: "x" } },
    })
  );
  // wheel + lock files still missing:
  assert.throws(() => readBundledPayload(dir), /bundled wheel missing/);
  fs.writeFileSync(path.join(bundled, "w.whl"), "");
  fs.writeFileSync(path.join(bundled, "r.txt"), "");
  assert.equal(readBundledPayload(dir).manifest.version, "1.0.0");
});

test("native bundled manifest validates metadata, containment, and source integrity", () => {
  const root = tmpDir("op-native-manifest-");
  writeBundledPayload(root, "1.0.0");
  const bundled = path.join(root, "bundled");
  const nativePath = path.join(bundled, "native", "linux-x64", "layout-native");
  fs.mkdirSync(path.dirname(nativePath), { recursive: true });
  fs.writeFileSync(nativePath, "native image");
  const manifestPath = path.join(bundled, "manifest.json");
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  const block = { target: "linux-x64", file: "native/linux-x64/layout-native", sha256: sha256File(nativePath) };
  const write = (native: unknown) => fs.writeFileSync(manifestPath, JSON.stringify({ ...manifest, native_layout: native }));
  write(block);
  assert.equal(readBundledPayload(root).nativeLayoutPath, nativePath);
  for (const bad of [null, {}, { ...block, target: ["linux-x64"] }, { ...block, target: "linux-mips" }, { ...block, sha256: "x" }]) {
    write(bad);
    assert.throws(() => readBundledPayload(root), /invalid native_layout/);
  }
  for (const file of ["../outside", "/tmp/outside", "C:\\outside.exe", "native/../outside", "native\\outside"]) {
    write({ ...block, file });
    assert.throws(() => readBundledPayload(root), /must stay within bundled/);
  }
  write({ ...block, file: "native/missing" });
  assert.throws(() => readBundledPayload(root), /native layout unavailable/);
  write({ ...block, sha256: "0".repeat(64) });
  assert.throws(() => readBundledPayload(root), /native layout checksum mismatch/);
  assert.equal(fs.readFileSync(nativePath, "utf8"), "native image", "hash rejection preserves the immutable bundle");
});

test("native bundled manifest rejects symlink escapes", { skip: process.platform === "win32" }, () => {
  const root = tmpDir("op-native-symlink-");
  writeBundledPayload(root, "1.0.0");
  const outside = path.join(root, "outside-native");
  fs.writeFileSync(outside, "native image");
  const bundled = path.join(root, "bundled");
  fs.symlinkSync(outside, path.join(bundled, "native-link"));
  const manifestPath = path.join(bundled, "manifest.json");
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  manifest.native_layout = { target: "linux-x64", file: "native-link", sha256: sha256File(outside) };
  fs.writeFileSync(manifestPath, JSON.stringify(manifest));
  assert.throws(() => readBundledPayload(root), /resolves outside bundled/);
  assert.equal(fs.readFileSync(outside, "utf8"), "native image");
});

test("Wasm bundled manifest validates both files, containment, and source integrity", () => {
  const root = tmpDir("op-wasm-manifest-");
  writeBundledPayload(root, "1.0.0");
  const bundled = path.join(root, "bundled");
  const modulePath = path.join(bundled, "wasm", "layout.cjs");
  const binaryPath = path.join(bundled, "wasm", "layout.wasm");
  fs.mkdirSync(path.dirname(modulePath), { recursive: true });
  fs.writeFileSync(modulePath, "module bytes");
  fs.writeFileSync(binaryPath, "binary bytes");
  const manifestPath = path.join(bundled, "manifest.json");
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  const block = {
    module: { file: "wasm/layout.cjs", sha256: sha256File(modulePath) },
    binary: { file: "wasm/layout.wasm", sha256: sha256File(binaryPath) },
  };
  const write = (wasm: unknown) => fs.writeFileSync(manifestPath, JSON.stringify({ ...manifest, wasm_layout: wasm }));
  write(block);
  assert.equal(readBundledPayload(root).wasmModulePath, modulePath);
  assert.equal(readBundledPayload(root).wasmBinaryPath, binaryPath);
  for (const bad of [
    null,
    {},
    { ...block, module: { ...block.module, file: "" } },
    { ...block, binary: { ...block.binary, sha256: "x" } },
  ]) {
    write(bad);
    assert.throws(() => readBundledPayload(root), /invalid wasm_layout/);
  }
  for (const file of ["../outside", "/tmp/outside", "C:\\outside.wasm", "wasm/../outside", "wasm\\layout.wasm"]) {
    write({ ...block, module: { ...block.module, file } });
    assert.throws(() => readBundledPayload(root), /must stay within bundled/);
  }
  write({ ...block, binary: { ...block.binary, file: "wasm/missing.wasm" } });
  assert.throws(() => readBundledPayload(root), /Wasm layout binary unavailable/);
  write({ ...block, module: { ...block.module, sha256: "0".repeat(64) } });
  assert.throws(() => readBundledPayload(root), /Wasm layout module checksum mismatch/);
  assert.equal(fs.readFileSync(modulePath, "utf8"), "module bytes", "hash rejection preserves the immutable bundle");
});

test("Wasm bundled manifest rejects symlink escapes", { skip: process.platform === "win32" }, () => {
  const root = tmpDir("op-wasm-symlink-");
  writeBundledPayload(root, "1.0.0");
  const bundled = path.join(root, "bundled");
  const outside = path.join(root, "outside-module");
  const binaryPath = path.join(bundled, "wasm", "layout.wasm");
  fs.writeFileSync(outside, "module bytes");
  fs.mkdirSync(path.dirname(binaryPath), { recursive: true });
  fs.writeFileSync(binaryPath, "binary bytes");
  fs.symlinkSync(outside, path.join(bundled, "module-link"));
  const manifestPath = path.join(bundled, "manifest.json");
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  manifest.wasm_layout = {
    module: { file: "module-link", sha256: sha256File(outside) },
    binary: { file: "wasm/layout.wasm", sha256: sha256File(binaryPath) },
  };
  fs.writeFileSync(manifestPath, JSON.stringify(manifest));
  assert.throws(() => readBundledPayload(root), /resolves outside bundled/);
  assert.equal(fs.readFileSync(outside, "utf8"), "module bytes");
});

test("readBundledPayload carries a valid update_notice and drops a malformed one", () => {
  const write = (notice: unknown): string => {
    const dir = tmpDir("op-notice-");
    const bundled = path.join(dir, "bundled");
    fs.mkdirSync(bundled);
    const manifest: Record<string, unknown> = {
      version: "1.0.0",
      wheel: "w.whl",
      requirements_lock: "r.txt",
      python_version: "3.12",
      uv: { version: "0.1.0", min_version: "0.1.0", sha256: { t: "x" } },
    };
    if (notice !== undefined) {
      manifest.update_notice = notice;
    }
    fs.writeFileSync(path.join(bundled, "manifest.json"), JSON.stringify(manifest));
    fs.writeFileSync(path.join(bundled, "w.whl"), "");
    fs.writeFileSync(path.join(bundled, "r.txt"), "");
    return dir;
  };

  const valid = readBundledPayload(write({ severity: "critical", title: "T", body: "B" }));
  assert.deepEqual(valid.manifest.update_notice, { severity: "critical", title: "T", body: "B" });

  // A malformed notice is ignored, not fatal to the whole payload.
  const malformed = readBundledPayload(write({ severity: "critical", title: 42 }));
  assert.equal(malformed.manifest.update_notice, undefined);

  const none = readBundledPayload(write(undefined));
  assert.equal(none.manifest.update_notice, undefined);
});

test("bootstrap lock excludes concurrent holders and reclaims stale ones", () => {
  const dir = tmpDir("op-lock-");
  const lock = acquireBootstrapLock(dir);
  assert.throws(() => acquireBootstrapLock(dir), BootstrapLockHeldError);
  // The live-holder case is the one callers must render as "wait", not "failed".
  try {
    acquireBootstrapLock(dir);
    assert.fail("a live holder must block a second acquire");
  } catch (error) {
    assert.equal(isLockHeld(error), true);
    assert.doesNotMatch(
      (error as Error).message,
      /another .*window/i,
      "the holder may be this very process, so the message must not blame another window"
    );
  }
  lock.release();
  // A dead-pid holder is reclaimed. Pid 2^22+ is unlikely to exist.
  const second = acquireBootstrapLock(dir, 4_194_000);
  second.release();
  const reclaimed = acquireBootstrapLock(dir);
  reclaimed.release();
});

test("version comparison is numeric, not lexicographic", () => {
  assert.equal(compareVersions("0.9.0", "0.11.0"), -1);
  assert.equal(compareVersions("1.2.3", "1.2.3"), 0);
  assert.equal(compareVersions("1.10.0", "1.9.9"), 1);
  assert.ok(versionAtLeast("0.11.26", "0.5.0"));
  assert.ok(!versionAtLeast("0.4.9", "0.5.0"));
});

test("a lock that cannot be reclaimed is a failure, not contention", () => {
  const dir = tmpDir("op-lock-");
  const lockDir = path.join(dir, "bootstrap.lock");
  fs.mkdirSync(lockDir, { recursive: true });
  // A dead owner: the reclaim path fires, but the directory cannot be recreated
  // because it is not actually removable here.
  fs.writeFileSync(
    path.join(lockDir, "owner.json"),
    JSON.stringify({ pid: 0x7ffffffe, acquired_at: new Date(0).toISOString() })
  );

  // Waiting on a holder that is already gone would be a false statement, so
  // this must not be classified as "someone else is working".
  try {
    const lock = acquireBootstrapLock(dir);
    lock.release(); // stale reclaim succeeded — the other legal outcome
  } catch (error) {
    assert.equal(
      isLockHeld(error),
      false,
      "a reclaim failure is a real error, not a wait-for-the-holder case"
    );
    assert.ok(error instanceof BootstrapLockUnavailableError);
  }
});
