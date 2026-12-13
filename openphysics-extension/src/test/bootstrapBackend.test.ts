import { execFileSync } from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
import test from "node:test";
import assert from "node:assert/strict";
import { tmpDir } from "./backendFixture";
import {
  detect,
  provision,
  recordInstalledArchitecture,
  removeBackend,
  removeTreeBestEffort,
  rollback,
  type BackendDeps,
} from "../bootstrap/backend";
import { sha256File } from "../bootstrap/download";
import { readJournal } from "../bootstrap/journal";
import type { PlatformLike } from "../bootstrap/paths";

/**
 * End-to-end backend-bootstrap scenarios over the REAL code path: real fs, real tar,
 * real spawns — with uv and python played by shell scripts, and the uv
 * "release" served by a fake fetch from a locally built archive. Linux-only
 * by construction (shell fixtures), like the daemon subprocess suites.
 */

const TRIPLE = "x86_64-unknown-linux-gnu";

interface Fixture {
  deps: BackendDeps;
  home: string;
  extensionRoot: string;
  bundledDir: string;
  fetchCalls: string[];
}

/** A fake `uv` shell script: --version, python install, venv, pip install.
 *  Its `--version` carries a target triple, as every real uv release does —
 *  the managed-copy reuse check reads it. Its `venv` writes a fake python that
 *  answers --selfcheck with `report`. Every invocation appends its argv and
 *  the uv-relevant environment to `$OP_UV_LOG` when that is set. */
function fakeUvScript(reportJson: string): string {
  return `#!/bin/sh
if [ -n "$OP_UV_LOG" ]; then
  echo "$* | UV_PYTHON_INSTALL_BIN=$UV_PYTHON_INSTALL_BIN" >> "$OP_UV_LOG"
fi
case "$1" in
  --version) echo "uv 0.99.0 (0123456789 2026-01-01 ${TRIPLE})"; exit 0 ;;
  python) exit 0 ;;
  venv)
    dir="$2"
    mkdir -p "$dir/bin"
    cat > "$dir/bin/python" <<'PYEOF'
#!/bin/sh
if [ "$1" = "-P" ] && [ "$2" = "-m" ] && [ "$3" = "openphysics.daemon" ] && [ "$4" = "--selfcheck" ]; then
  cat "$(dirname "$0")/selfcheck.json"
  exit 0
fi
if [ "$1" = "-I" ] && [ "$2" = "-c" ]; then
  mkdir -p "$5"
  touch "$5/execution.lock"
  printf "removed\\n" > "$5/disabled"
  printf '{"ok":true}\\n'
  exit 0
fi
exit 0
PYEOF
    chmod +x "$dir/bin/python"
    printf '%s\\n' '${reportJson}' > "$dir/bin/selfcheck.json"
    exit 0 ;;
  pip) exit 0 ;;
esac
exit 1
`;
}

function buildUvArchive(workDir: string, script: string): string {
  const stage = path.join(workDir, `uv-${TRIPLE}`);
  fs.mkdirSync(stage, { recursive: true });
  const binary = path.join(stage, "uv");
  fs.writeFileSync(binary, script);
  fs.chmodSync(binary, 0o755);
  const archive = path.join(workDir, `uv-${TRIPLE}.tar.gz`);
  execFileSync("tar", ["-czf", archive, "-C", workDir, `uv-${TRIPLE}`]);
  return archive;
}

function writeBundled(
  extensionRoot: string,
  version: string,
  uvSha: string
): void {
  const bundled = path.join(extensionRoot, "bundled");
  fs.mkdirSync(bundled, { recursive: true });
  fs.writeFileSync(path.join(bundled, "openphysics.whl"), "fake-wheel");
  fs.writeFileSync(path.join(bundled, "requirements.lock.txt"), "");
  fs.writeFileSync(
    path.join(bundled, "manifest.json"),
    JSON.stringify({
      version,
      wheel: "openphysics.whl",
      requirements_lock: "requirements.lock.txt",
      python_version: "3.12",
      uv: { version: "0.99.0", min_version: "0.5.0", sha256: { [TRIPLE]: uvSha } },
    })
  );
}

function fakeNativeScript(identity = "original"): string {
  return `#!/bin/sh
# ${identity}
if [ "$1" != "defaults" ] || [ "$#" -ne 2 ]; then exit 1; fi
printf 'OPINPUT2\\003\\000\\000\\000\\000\\000\\000\\000' > "$2"
`;
}

function writeBundledNative(extensionRoot: string, script: string, target = "linux-x64"): string {
  const bundled = path.join(extensionRoot, "bundled");
  const file = `native/${target}/layout-native`;
  const executable = path.join(bundled, file);
  fs.mkdirSync(path.dirname(executable), { recursive: true });
  fs.writeFileSync(executable, script);
  // A VSIX need not preserve an executable mode: provisioning supplies it.
  fs.chmodSync(executable, 0o644);
  const manifestPath = path.join(bundled, "manifest.json");
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  manifest.native_layout = { target, file, sha256: sha256File(executable) };
  fs.writeFileSync(manifestPath, JSON.stringify(manifest));
  return executable;
}

function writeBundledWasm(extensionRoot: string, module = "module source", binary = "wasm image"): {
  modulePath: string;
  binaryPath: string;
} {
  const bundled = path.join(extensionRoot, "bundled");
  const modulePath = path.join(bundled, "wasm", "layout.cjs");
  const binaryPath = path.join(bundled, "wasm", "layout.wasm");
  fs.mkdirSync(path.dirname(modulePath), { recursive: true });
  fs.writeFileSync(modulePath, module);
  fs.writeFileSync(binaryPath, binary);
  const manifestPath = path.join(bundled, "manifest.json");
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  manifest.wasm_layout = {
    module: { file: "wasm/layout.cjs", sha256: sha256File(modulePath) },
    binary: { file: "wasm/layout.wasm", sha256: sha256File(binaryPath) },
  };
  fs.writeFileSync(manifestPath, JSON.stringify(manifest));
  return { modulePath, binaryPath };
}

function writeBundledFile(extensionRoot: string, file: string, contents: string): string {
  const bundledPath = path.join(extensionRoot, "bundled", file);
  fs.mkdirSync(path.dirname(bundledPath), { recursive: true });
  fs.writeFileSync(bundledPath, contents);
  return bundledPath;
}

function makeFixture(options: { version?: string; selfcheck?: object; badSha?: boolean; native?: boolean } = {}): Fixture {
  const version = options.version ?? "9.9.9";
  const report =
    options.selfcheck
    ?? {
      ok: true,
      version,
      skill_source_provenance: "package",
      skill_blocks: 5,
      machine: "x86_64",
      hardware: "x86_64",
    };
  const root = tmpDir("op-backend-");
  // A space in the home path keeps the no-shell spawn discipline honest.
  const home = path.join(root, "back end", "openphysics");
  const extensionRoot = path.join(root, "ext");
  const emptyPathDir = path.join(root, "emptypath");
  fs.mkdirSync(emptyPathDir, { recursive: true });
  const archive = buildUvArchive(path.join(root, "release"), fakeUvScript(JSON.stringify(report)));
  writeBundled(extensionRoot, version, options.badSha ? "0".repeat(64) : sha256File(archive));
  if (options.native) {
    writeBundledNative(extensionRoot, fakeNativeScript());
  }
  const fetchCalls: string[] = [];
  const fakeFetch: typeof fetch = async (input) => {
    const url = String(input);
    fetchCalls.push(url);
    return new Response(fs.readFileSync(archive), { status: 200 });
  };
  const host: PlatformLike = {
    platform: "linux",
    arch: "x64",
    env: { PATH: emptyPathDir },
    homedir: root,
  };
  return {
    deps: { extensionRoot, host, homeOverride: home, fetchImpl: fakeFetch },
    home,
    extensionRoot,
    bundledDir: path.join(extensionRoot, "bundled"),
    fetchCalls,
  };
}

test("detect: no payload / fresh / healthy / update / downgrade / incomplete", async () => {
  const fixture = makeFixture();
  // no payload
  const bare = tmpDir("op-bare-");
  assert.equal(detect({ ...fixture.deps, extensionRoot: bare }).status, "no-payload");
  // fresh
  assert.equal(detect(fixture.deps).status, "fresh");
  // provision -> healthy
  await provision(fixture.deps);
  assert.equal(detect(fixture.deps).status, "healthy");
  // bump bundled version -> update
  writeBundled(fixture.extensionRoot, "9.9.10", JSON.parse(fs.readFileSync(path.join(fixture.bundledDir, "manifest.json"), "utf8")).uv.sha256[TRIPLE]);
  assert.equal(detect(fixture.deps).status, "update");
  // lower bundled version -> downgrade
  writeBundled(fixture.extensionRoot, "9.9.8", JSON.parse(fs.readFileSync(path.join(fixture.bundledDir, "manifest.json"), "utf8")).uv.sha256[TRIPLE]);
  assert.equal(detect(fixture.deps).status, "downgrade");
  // unsupported arch
  assert.equal(
    detect({ ...fixture.deps, host: { ...fixture.deps.host, arch: "mips" } }).status,
    "unsupported"
  );
});

test("provision: happy path downloads uv, stages, verifies, swaps, journals", async () => {
  const fixture = makeFixture();
  const steps: string[] = [];
  const state = await provision({ ...fixture.deps, report: (step) => steps.push(step) });

  assert.equal(state.wheel_version, "9.9.9");
  assert.equal(state.uv_provenance, "managed");
  assert.equal(state.uv_path, path.join(fixture.home, "bin", "uv"));
  assert.equal(state.in_progress_step, undefined);
  assert.ok(fs.existsSync(path.join(fixture.home, "venv", "bin", "python")));
  assert.ok(!fs.existsSync(path.join(fixture.home, "venv.staging")));
  assert.ok(!fs.readdirSync(fixture.home).some((entry) => entry.startsWith("venv.staging-")));
  assert.ok(fs.existsSync(path.join(fixture.home, "state.json")));
  // The uv release was fetched exactly once, from the pinned URL.
  assert.equal(fixture.fetchCalls.length, 1);
  assert.match(fixture.fetchCalls[0], /astral-sh\/uv\/releases\/download\/0\.99\.0\//);
  // Archive + extract scratch cleaned up.
  assert.ok(!fs.existsSync(path.join(fixture.home, `uv-${TRIPLE}.tar.gz`)));
  // resolve-uv reports twice (locate, then download detail) — compare the
  // deduplicated step order.
  assert.deepEqual([...new Set(steps)], [
    "preflight",
    "resolve-uv",
    "install-python",
    "create-venv",
    "install-wheel",
    "verify-swap",
  ]);
});

test("locked transient cleanup is deferred instead of failing provisioning", () => {
  const lines: string[] = [];
  const locked = Object.assign(new Error("native module is still mapped"), { code: "EPERM" });
  const removed = removeTreeBestEffort(
    "C:\\backend\\venv.prev.retired-test",
    (line) => lines.push(line),
    () => {
      throw locked;
    }
  );
  assert.equal(removed, false);
  assert.equal(lines.length, 1);
  assert.match(lines[0], /cleanup deferred/);
  assert.match(lines[0], /native module is still mapped/);
});

test("provision: checksum mismatch aborts before anything goes live", async () => {
  const fixture = makeFixture({ badSha: true });
  await assert.rejects(provision(fixture.deps), /checksum mismatch/);
  assert.ok(!fs.existsSync(path.join(fixture.home, "venv")));
  assert.ok(!fs.existsSync(path.join(fixture.home, "bin", "uv")));
  // Journal shows the interrupted step -> detect offers resume.
  assert.equal(detect(fixture.deps).status, "incomplete");
});

test("provision: failed selfcheck never swaps the venv live", async () => {
  const fixture = makeFixture({
    selfcheck: { ok: true, version: "9.9.9", skill_source_provenance: "checkout", skill_blocks: 5 },
  });
  await assert.rejects(provision(fixture.deps), /refusing to activate/);
  assert.ok(!fs.existsSync(path.join(fixture.home, "venv")));
  assert.equal(detect(fixture.deps).status, "incomplete");
  // Resume after the failure cause is gone (the fake couples the selfcheck
  // verdict to the uv script, so swap in a passing one) — same payload, same
  // home, rerun provision: it completes and goes healthy.
  const managedUv = path.join(fixture.home, "bin", "uv");
  fs.writeFileSync(
    managedUv,
    fakeUvScript(JSON.stringify({ ok: true, version: "9.9.9", skill_source_provenance: "package", skill_blocks: 5 }))
  );
  fs.chmodSync(managedUv, 0o755);
  const resumed = await provision(fixture.deps);
  assert.equal(resumed.wheel_version, "9.9.9");
  assert.equal(detect(fixture.deps).status, "healthy");
});

test("provision: a system uv on PATH is never used", async () => {
  // A system uv meeting the version floor is still whatever architecture it
  // happens to be, and a Homebrew-under-Rosetta copy is how an x86_64 uv — and
  // then an x86_64 CPython — reached an Apple Silicon machine. Provisioning is
  // always the pinned managed build.
  const fixture = makeFixture();
  const pathDir = tmpDir("op-syspath-");
  const systemUv = path.join(pathDir, "uv");
  fs.writeFileSync(
    systemUv,
    fakeUvScript(JSON.stringify({ ok: true, version: "9.9.9", skill_source_provenance: "package", skill_blocks: 5 }))
  );
  fs.chmodSync(systemUv, 0o755);
  const deps: BackendDeps = {
    ...fixture.deps,
    host: { ...fixture.deps.host, env: { PATH: pathDir } },
  };
  const state = await provision(deps);
  assert.equal(state.uv_provenance, "managed");
  assert.equal(state.uv_path, path.join(fixture.home, "bin", "uv"));
  assert.equal(fixture.fetchCalls.length, 1, "the pinned build is downloaded, PATH notwithstanding");
});

test("provision: the interpreter is requested by architecture, with no bin shim", async () => {
  const fixture = makeFixture();
  const log = path.join(tmpDir("op-uvlog-"), "uv.log");
  process.env.OP_UV_LOG = log;
  try {
    await provision(fixture.deps);
  } finally {
    delete process.env.OP_UV_LOG;
  }
  const runs = fs.readFileSync(log, "utf8").trim().split("\n");
  // Both requests name one CPython build for this hardware. With a bare "3.12"
  // uv installs the build matching its own binary, which is what put a
  // translated interpreter on an Apple Silicon machine.
  assert.ok(
    runs.some((run) => run.startsWith("python install cpython-3.12-linux-x86_64-gnu ")),
    `install argv: ${runs.join(" / ")}`
  );
  assert.ok(
    runs.some((run) => run.startsWith("venv ") && run.includes(" --python cpython-3.12-linux-x86_64-gnu ")),
    `venv argv: ${runs.join(" / ")}`
  );
  // Every uv run that does work is containment-scoped, including the one that
  // would otherwise link python3.12 into ~/.local/bin. (`--version` is probed
  // through the bare runner: a version banner needs no containment.)
  const working = runs.filter((run) => !run.startsWith("--version "));
  assert.ok(working.length >= 3);
  assert.ok(
    working.every((run) => run.endsWith("| UV_PYTHON_INSTALL_BIN=0")),
    `uv runs: ${working.join(" / ")}`
  );
});

test("detect: a journal whose two architectures disagree reports a translated build", async () => {
  const fixture = makeFixture();
  await provision(fixture.deps);
  const stateFile = path.join(fixture.home, "state.json");

  // A native install: the readings agree.
  assert.equal(readJournal(stateFile)?.python_machine, "x86_64");
  assert.equal(detect(fixture.deps).translated, false);

  // A Rosetta Mac: an x86_64 interpreter on aarch64 hardware.
  const journal = readJournal(stateFile)!;
  journal.hardware_architecture = "aarch64";
  fs.writeFileSync(stateFile, JSON.stringify(journal));
  assert.equal(detect(fixture.deps).translated, true);
  assert.equal(detect(fixture.deps).status, "healthy", "a translated build still works, only slower");

  // An install provisioned before the readings existed says nothing either way.
  delete journal.python_machine;
  delete journal.hardware_architecture;
  fs.writeFileSync(stateFile, JSON.stringify(journal));
  assert.equal(detect(fixture.deps).translated, false);

  // …until the activation-time recorder takes one selfcheck and journals both.
  assert.equal(await recordInstalledArchitecture(fixture.deps), true);
  assert.equal(readJournal(stateFile)?.hardware_architecture, "x86_64");
  // Once recorded it is not re-taken.
  assert.equal(await recordInstalledArchitecture(fixture.deps), false);
});

test("provision: a managed uv built for another architecture is replaced", async () => {
  const fixture = makeFixture();
  await provision(fixture.deps);
  assert.equal(fixture.fetchCalls.length, 1);

  // The pinned version, reusable as far as the version goes.
  await provision(fixture.deps, { force: true });
  assert.equal(fixture.fetchCalls.length, 1, "the same build is reused");

  // The pinned version built for a machine this one only emulates: the version
  // check alone would keep it, and the interpreter would follow it.
  const managedUv = path.join(fixture.home, "bin", "uv");
  fs.writeFileSync(
    managedUv,
    fakeUvScript(JSON.stringify({ ok: true, version: "9.9.9", skill_source_provenance: "package", skill_blocks: 5, machine: "x86_64", hardware: "x86_64" }))
      .replace(`${TRIPLE}`, "aarch64-apple-darwin")
  );
  fs.chmodSync(managedUv, 0o755);
  await provision(fixture.deps, { force: true });
  assert.equal(fixture.fetchCalls.length, 2, "a foreign-architecture uv is replaced, not reused");
});

test("provision: an aborted signal cancels without going live", async () => {
  const fixture = makeFixture();
  const controller = new AbortController();
  controller.abort();
  await assert.rejects(
    () => provision(fixture.deps, { signal: controller.signal }),
    (err: Error) => err.name === "CommandCancelledError"
  );
  // Nothing was swapped in; the stable venv interpreter never appeared.
  assert.ok(!fs.existsSync(path.join(fixture.home, "venv", "bin", "python")));
});

test("update + rollback: stable venv path, prev retained, journal follows", async () => {
  const fixture = makeFixture();
  await provision(fixture.deps);

  // New extension build: version 9.9.10, new archive whose python reports it.
  const nextRoot = tmpDir("op-next-");
  const nextArchive = buildUvArchive(
    path.join(nextRoot, "release"),
    fakeUvScript(JSON.stringify({ ok: true, version: "9.9.10", skill_source_provenance: "package", skill_blocks: 5 }))
  );
  writeBundled(nextRoot, "9.9.10", sha256File(nextArchive));
  const nextFetch: typeof fetch = async () => new Response(fs.readFileSync(nextArchive), { status: 200 });
  const nextDeps: BackendDeps = { ...fixture.deps, extensionRoot: nextRoot, fetchImpl: nextFetch };

  assert.equal(detect(nextDeps).status, "update");
  const updated = await provision(nextDeps);
  assert.equal(updated.wheel_version, "9.9.10");
  assert.ok(fs.existsSync(path.join(fixture.home, "venv.prev")));
  assert.equal(detect(nextDeps).status, "healthy");

  await rollback(nextDeps);
  const journal = readJournal(path.join(fixture.home, "state.json"));
  assert.equal(journal?.wheel_version, "9.9.9");
  assert.equal(detect(nextDeps).status, "update");
});

test("update retires an occupied prev slot without deleting it on the critical path", async () => {
  const fixture = makeFixture();
  await provision(fixture.deps);

  const previous = path.join(fixture.home, "venv.prev");
  const legacyStaging = path.join(fixture.home, "venv.staging");
  fs.mkdirSync(previous, { recursive: true });
  fs.writeFileSync(path.join(previous, "older-rollback.txt"), "preserve until the swap succeeds");
  fs.mkdirSync(legacyStaging, { recursive: true });
  fs.writeFileSync(path.join(legacyStaging, "interrupted-attempt.txt"), "stale");

  const nextRoot = tmpDir("op-retire-next-");
  const nextArchive = buildUvArchive(
    path.join(nextRoot, "release"),
    fakeUvScript(JSON.stringify({ ok: true, version: "9.9.10", skill_source_provenance: "package", skill_blocks: 5 }))
  );
  writeBundled(nextRoot, "9.9.10", sha256File(nextArchive));
  const logs: string[] = [];
  const nextDeps: BackendDeps = {
    ...fixture.deps,
    extensionRoot: nextRoot,
    fetchImpl: async () => new Response(fs.readFileSync(nextArchive), { status: 200 }),
    log: (line) => logs.push(line),
  };

  await provision(nextDeps);

  assert.ok(fs.existsSync(path.join(fixture.home, "venv", "bin", "python")));
  assert.ok(fs.existsSync(path.join(previous, "bin", "python")));
  assert.ok(!fs.existsSync(path.join(previous, "older-rollback.txt")));
  assert.ok(logs.some((line) => line.includes("retired") && line.includes("venv.prev")));
  assert.ok(!fs.readdirSync(fixture.home).some((entry) => entry.startsWith("venv.staging-")));
});

test("retry after an interrupted swap preserves prev when live venv is absent", async () => {
  const fixture = makeFixture();
  await provision(fixture.deps);
  const live = path.join(fixture.home, "venv");
  const previous = path.join(fixture.home, "venv.prev");
  fs.renameSync(live, previous);
  const journal = readJournal(path.join(fixture.home, "state.json"));
  assert.ok(journal);
  journal.in_progress_step = "verify-swap";
  journal.in_progress_version = "9.9.10";
  fs.writeFileSync(path.join(previous, "recovery-marker.txt"), "keep me");
  fs.writeFileSync(path.join(fixture.home, "state.json"), JSON.stringify(journal));

  await provision(fixture.deps);

  assert.ok(fs.existsSync(path.join(live, "bin", "python")));
  assert.equal(fs.readFileSync(path.join(previous, "recovery-marker.txt"), "utf8"), "keep me");
});

test("removeBackend removes an uninstalled home without creating a layout fence", async () => {
  const fixture = makeFixture();
  fs.mkdirSync(fixture.home, { recursive: true });
  assert.equal(await removeBackend(fixture.deps), fixture.home);
  assert.ok(!fs.existsSync(fixture.home));
});

test("removeBackend retains a disabled gate after creating an absent execution namespace", async () => {
  const fixture = makeFixture();
  await provision(fixture.deps);
  const execution = path.join(fixture.home, "cache", "layout", "execution");
  assert.ok(!fs.existsSync(execution));
  const removed = await removeBackend(fixture.deps);
  assert.equal(removed, fixture.home);
  assert.deepEqual(fs.readdirSync(fixture.home), ["cache"]);
  assert.deepEqual(fs.readdirSync(path.join(fixture.home, "cache", "layout")), ["execution"]);
  assert.deepEqual(fs.readdirSync(execution).sort(), ["disabled", "execution.lock"]);
  const gate = path.join(execution, "execution.lock");
  const inode = fs.statSync(gate).ino;
  assert.equal(fs.readFileSync(path.join(execution, "disabled"), "utf8"), "removed\n");
  assert.equal(await removeBackend(fixture.deps), fixture.home);
  assert.equal(fs.statSync(gate).ino, inode);
});

test("removeBackend never deletes user files in a shared/mis-set home", async () => {
  const fixture = makeFixture();
  await provision(fixture.deps);
  // A home the user also keeps their own files in (the mis-set-home hazard).
  const userFile = path.join(fixture.home, "my-notes.txt");
  const userDir = path.join(fixture.home, "papers");
  fs.writeFileSync(userFile, "do not delete");
  fs.mkdirSync(userDir);
  fs.writeFileSync(path.join(userDir, "draft.tex"), "keep me");

  const removed = await removeBackend(fixture.deps);
  assert.equal(removed, fixture.home);
  // The backend's own entries are gone…
  assert.ok(!fs.existsSync(path.join(fixture.home, "venv")));
  assert.ok(!fs.existsSync(path.join(fixture.home, "state.json")));
  // …but the user's files and the home directory itself survive.
  assert.ok(fs.existsSync(fixture.home));
  assert.equal(fs.readFileSync(userFile, "utf8"), "do not delete");
  assert.equal(fs.readFileSync(path.join(userDir, "draft.tex"), "utf8"), "keep me");
});

test("removeBackend quiesces layout and retains only its stable gate and disabled marker", async () => {
  const fixture = makeFixture();
  await provision(fixture.deps);
  const execution = path.join(fixture.home, "cache", "layout", "execution");
  fs.mkdirSync(execution, { recursive: true });
  const gate = path.join(execution, "execution.lock");
  fs.writeFileSync(gate, "");
  const inode = fs.statSync(gate).ino;
  fs.writeFileSync(path.join(execution, "broker.json"), "runtime metadata");
  fs.mkdirSync(path.join(fixture.home, "cache", "layout", "project"));
  fs.writeFileSync(path.join(fixture.home, "cache", "layout", "project", "large-result.bin"), Buffer.alloc(4096));
  fs.writeFileSync(path.join(fixture.home, "layout-backend.json"), "selection receipt");
  const interpreter = path.join(fixture.home, "venv", "bin", "python");
  fs.writeFileSync(interpreter, '#!/bin/sh\n[ "$1" = "-I" ] || exit 1\nprintf "removed\\n" > "$5/disabled"\nprintf \'{"ok":true}\\n\'\n');

  assert.equal(await removeBackend(fixture.deps), fixture.home);
  assert.equal(fs.statSync(gate).ino, inode);
  assert.equal(fs.readFileSync(path.join(execution, "disabled"), "utf8"), "removed\n");
  assert.deepEqual(fs.readdirSync(execution).sort(), ["disabled", "execution.lock"]);
  assert.deepEqual(fs.readdirSync(fixture.home), ["cache"]);
  assert.deepEqual(fs.readdirSync(path.join(fixture.home, "cache", "layout")), ["execution"]);
  // A repeated remove needs no interpreter after the proven shutdown.
  assert.equal(await removeBackend(fixture.deps), fixture.home);
  assert.equal(fs.statSync(gate).ino, inode);
});

test("removeBackend leaves the installation intact when layout is active", async () => {
  const fixture = makeFixture();
  await provision(fixture.deps);
  const execution = path.join(fixture.home, "cache", "layout", "execution");
  fs.mkdirSync(execution, { recursive: true });
  fs.writeFileSync(path.join(execution, "execution.lock"), "");
  fs.writeFileSync(path.join(fixture.home, "venv", "bin", "python"),
    '#!/bin/sh\nprintf \'{"ok":false,"error":"Graph layout is active."}\\n\'\nexit 1\n');
  await assert.rejects(removeBackend(fixture.deps), /Graph layout is active/);
  assert.ok(fs.existsSync(path.join(fixture.home, "venv", "bin", "python")));
  assert.ok(fs.existsSync(path.join(fixture.home, "state.json")));
  assert.ok(!fs.existsSync(path.join(execution, "disabled")));
});

test("removeBackend fences a registered runtime before its first solve creates a gate", async () => {
  const fixture = makeFixture();
  await provision(fixture.deps);
  const execution = path.join(fixture.home, "cache", "layout", "execution");
  fs.mkdirSync(execution, { recursive: true });
  fs.writeFileSync(path.join(execution, "runtime.json"), "registered before first solve");
  fs.writeFileSync(path.join(fixture.home, "venv", "bin", "python"),
    '#!/bin/sh\ntouch "$5/execution.lock"\nprintf "removed\\n" > "$5/disabled"\nprintf \'{"ok":true}\\n\'\n');
  await removeBackend(fixture.deps);
  assert.deepEqual(fs.readdirSync(execution).sort(), ["disabled", "execution.lock"]);
  assert.deepEqual(fs.readdirSync(fixture.home), ["cache"]);
});

test("removeBackend fences busy first admission when the installed backend has no execution namespace yet", async () => {
  const fixture = makeFixture();
  await provision(fixture.deps);
  const execution = path.join(fixture.home, "cache", "layout", "execution");
  assert.ok(!fs.existsSync(execution));
  const interpreter = path.join(fixture.home, "venv", "bin", "python");
  fs.writeFileSync(interpreter,
    '#!/bin/sh\n[ "$1" = "-I" ] && [ "$2" = "-c" ] || exit 90\nmkdir -p "$5"\ntouch "$5/execution.lock"\nprintf \'{"ok":false,"error":"Graph layout is active."}\\n\'\nexit 1\n');

  await assert.rejects(removeBackend(fixture.deps), /Graph layout is active/);
  assert.ok(fs.existsSync(interpreter), "the installed backend remains intact while admission is busy");
  assert.ok(fs.existsSync(path.join(fixture.home, "state.json")));
  assert.ok(fs.existsSync(path.join(execution, "execution.lock")), "the concurrent first admission created its gate");
});

test("only successful verified provisioning re-enables layout after removal", async () => {
  const fixture = makeFixture({ native: true });
  await provision(fixture.deps);
  const execution = path.join(fixture.home, "cache", "layout", "execution");
  fs.mkdirSync(execution, { recursive: true });
  const disabled = path.join(execution, "disabled");
  fs.writeFileSync(disabled, "removed\n");
  const native = path.join(fixture.bundledDir, "native", "linux-x64", "layout-native");
  const original = fs.readFileSync(native);
  fs.writeFileSync(native, "corrupt bytes");
  await assert.rejects(provision(fixture.deps, { force: true }), /checksum mismatch/);
  assert.ok(fs.existsSync(disabled));
  fs.writeFileSync(native, original);
  await provision(fixture.deps, { force: true });
  assert.ok(!fs.existsSync(disabled));
  fs.writeFileSync(disabled, "removed\n");
  await provision(fixture.deps);
  assert.ok(!fs.existsSync(disabled), "the verified already-current path also enables layout");
});

test("provision: a second run at the same version is a no-op, but still sweeps cleanup", async () => {
  const fixture = makeFixture();
  await provision(fixture.deps);

  // Leftovers a previous run deferred (Windows keeps native modules mapped, so
  // deletion is retried later rather than failing the update).
  const retired = path.join(fixture.home, "venv.prev.retired-abc");
  const staleStaging = path.join(fixture.home, "venv.staging-old");
  fs.mkdirSync(retired, { recursive: true });
  fs.mkdirSync(staleStaging, { recursive: true });
  fs.mkdirSync(path.join(fixture.home, "venv.prev"), { recursive: true });

  const steps: string[] = [];
  const state = await provision({ ...fixture.deps, report: (step) => steps.push(step) });

  assert.equal(state.wheel_version, "9.9.9");
  assert.ok(!steps.includes("create-venv"), "the identical environment is not rebuilt");
  assert.ok(
    !fs.readdirSync(fixture.home).some((entry) => entry.startsWith("venv.staging-")),
    "no staging directory is created for work that is not needed"
  );
  // Cleanup is the one thing the short-circuit must not skip: once the backend
  // is current, this path is every later run, so a deferred delete would leak
  // forever if it returned early.
  assert.ok(!fs.existsSync(retired), "a deferred rollback copy is still collected");
  assert.ok(!fs.existsSync(staleStaging), "so is stale staging");
  assert.ok(fs.existsSync(path.join(fixture.home, "venv", "bin", "python")), "the live venv is untouched");
});

test("provision: force rebuilds even when the installed version already matches", async () => {
  const fixture = makeFixture();
  await provision(fixture.deps);

  const steps: string[] = [];
  const state = await provision({ ...fixture.deps, report: (step) => steps.push(step) }, { force: true });

  assert.equal(state.wheel_version, "9.9.9");
  assert.ok(
    steps.includes("create-venv"),
    "an explicit Reinstall is a repair request: it must rebuild, not report success and do nothing"
  );
  assert.ok(fs.existsSync(path.join(fixture.home, "venv.prev")), "the replaced environment is kept for rollback");
});

test("provision: a live venv that fails its selfcheck is rebuilt rather than trusted", async () => {
  const fixture = makeFixture();
  await provision(fixture.deps);

  // The interpreter is present but broken — exactly the corruption the version
  // comparison alone cannot see.
  fs.writeFileSync(path.join(fixture.home, "venv", "bin", "python"), "#!/bin/sh\nexit 1\n");

  const steps: string[] = [];
  await provision({ ...fixture.deps, report: (step) => steps.push(step) });

  assert.ok(steps.includes("create-venv"), "a broken environment is not mistaken for a current one");
});

test("native layout is staged, verified, receipted, and reused at the same version", async () => {
  const fixture = makeFixture({ native: true });
  await provision(fixture.deps);
  const nativeDir = path.join(fixture.home, "venv", "native");
  const executable = path.join(nativeDir, "layout-native");
  assert.equal(fs.readFileSync(executable, "utf8"), fakeNativeScript());
  assert.equal(fs.statSync(executable).mode & 0o777, 0o755);
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(nativeDir, "manifest.json"), "utf8")), {
    target: "linux-x64",
    sha256: sha256File(executable),
  });
  assert.ok(!fs.existsSync(path.join(nativeDir, ".verify-request")), "native smoke output is temporary");
  assert.equal(detect(fixture.deps).status, "healthy");
  const steps: string[] = [];
  await provision({ ...fixture.deps, report: (step) => steps.push(step) });
  assert.ok(!steps.includes("create-venv"), "a matching wheel and native image need no rebuild");
});

test("Wasm fallback is staged and a failing native launch does not block or reinstall it", async () => {
  const fixture = makeFixture({ native: true });
  writeBundledNative(fixture.extensionRoot, "#!/bin/sh\necho blocked >&2\nexit 126\n");
  const wasm = writeBundledWasm(fixture.extensionRoot, "module fallback", "wasm fallback");

  await provision(fixture.deps);

  const wasmDir = path.join(fixture.home, "venv", "wasm");
  assert.equal(fs.readFileSync(path.join(wasmDir, "layout.cjs"), "utf8"), "module fallback");
  assert.equal(fs.readFileSync(path.join(wasmDir, "layout.wasm"), "utf8"), "wasm fallback");
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(wasmDir, "manifest.json"), "utf8")), {
    module: { file: "wasm/layout.cjs", sha256: sha256File(wasm.modulePath) },
    binary: { file: "wasm/layout.wasm", sha256: sha256File(wasm.binaryPath) },
  });
  assert.equal(fs.readFileSync(path.join(fixture.home, "venv", "native", "layout-native"), "utf8"), "#!/bin/sh\necho blocked >&2\nexit 126\n");
  fs.rmSync(path.join(fixture.home, "venv", "native", "layout-native"));
  assert.equal(detect(fixture.deps).status, "healthy");

  const steps: string[] = [];
  await provision({ ...fixture.deps, report: (step) => steps.push(step) });
  assert.ok(!steps.includes("create-venv"), "runtime launch selection does not trigger an install repair loop");
});

test("a Wasm payload allows installation when the bundled native target differs", async () => {
  const fixture = makeFixture({ native: true });
  writeBundledNative(fixture.extensionRoot, fakeNativeScript(), "linux-arm64");
  writeBundledWasm(fixture.extensionRoot);

  assert.notEqual(detect(fixture.deps).status, "unsupported");
  await provision(fixture.deps);
  assert.equal(fs.existsSync(path.join(fixture.home, "venv", "native", "layout-native")), false);
  assert.equal(fs.existsSync(path.join(fixture.home, "venv", "wasm", "layout.wasm")), true);
  assert.equal(detect(fixture.deps).status, "healthy");
});

test("Wasm fallback permits denied native execution but does not conceal native corruption", async () => {
  const fixture = makeFixture({ native: true });
  writeBundledWasm(fixture.extensionRoot);
  await provision(fixture.deps);
  const native = path.join(fixture.home, "venv", "native", "layout-native");
  fs.chmodSync(native, 0o600);
  assert.equal(detect(fixture.deps).status, "healthy");
  fs.writeFileSync(native, "corrupt image");
  assert.equal(detect(fixture.deps).status, "incomplete");
});

test("Wasm installation damage is detected and repaired", async () => {
  const fixture = makeFixture();
  writeBundledWasm(fixture.extensionRoot);
  await provision(fixture.deps);
  fs.writeFileSync(path.join(fixture.home, "venv", "wasm", "layout.wasm"), "corrupt");
  assert.equal(detect(fixture.deps).status, "incomplete");
  const steps: string[] = [];
  await provision({ ...fixture.deps, report: (step) => steps.push(step) });
  assert.ok(steps.includes("create-venv"));
  assert.equal(detect(fixture.deps).status, "healthy");
});

test("Wasm bytes changed during provisioning are rejected before the venv swap", async () => {
  const fixture = makeFixture();
  const wasm = writeBundledWasm(fixture.extensionRoot);
  await assert.rejects(provision({
    ...fixture.deps,
    report: (step) => {
      if (step === "install-wheel") {
        fs.writeFileSync(wasm.binaryPath, "changed after manifest validation");
      }
    },
  }), /staged Wasm layout checksum mismatch/);
  assert.equal(fs.existsSync(path.join(fixture.home, "venv")), false);
  assert.equal(fs.readFileSync(wasm.binaryPath, "utf8"), "changed after manifest validation");
});

test("native and Wasm notices are discovered, installed, receipted, and health-checked", async () => {
  const fixture = makeFixture({ native: true });
  writeBundledWasm(fixture.extensionRoot);
  const nativeNotice = writeBundledFile(fixture.extensionRoot, "native/linux-x64/XXHASH-LICENSE.txt", "native notice");
  const wasmNotice = writeBundledFile(fixture.extensionRoot, "wasm/EMSCRIPTEN-LICENSE.txt", "Wasm notice");
  writeBundledFile(fixture.extensionRoot, "wasm/runtime-data.bin", "not a notice");

  await provision(fixture.deps);

  const nativeDir = path.join(fixture.home, "venv", "native");
  const wasmDir = path.join(fixture.home, "venv", "wasm");
  assert.equal(fs.readFileSync(path.join(nativeDir, "XXHASH-LICENSE.txt"), "utf8"), "native notice");
  assert.equal(fs.readFileSync(path.join(wasmDir, "EMSCRIPTEN-LICENSE.txt"), "utf8"), "Wasm notice");
  assert.equal(fs.existsSync(path.join(wasmDir, "runtime-data.bin")), false);
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(nativeDir, "manifest.json"), "utf8")).licenses, [
    { file: "XXHASH-LICENSE.txt", sha256: sha256File(nativeNotice) },
  ]);
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(wasmDir, "manifest.json"), "utf8")).licenses, [
    { file: "EMSCRIPTEN-LICENSE.txt", sha256: sha256File(wasmNotice) },
  ]);
  assert.equal(detect(fixture.deps).status, "healthy");

  fs.rmSync(path.join(nativeDir, "XXHASH-LICENSE.txt"));
  assert.equal(detect(fixture.deps).status, "incomplete");
  await provision(fixture.deps);
  assert.equal(detect(fixture.deps).status, "healthy");
});

test("a runtime notice changed during provisioning fails its staged checksum", async () => {
  const fixture = makeFixture();
  writeBundledWasm(fixture.extensionRoot);
  const notice = writeBundledFile(fixture.extensionRoot, "wasm/MUSL-COPYRIGHT.txt", "original notice");
  await assert.rejects(provision({
    ...fixture.deps,
    report: (step) => {
      if (step === "install-wheel") {
        fs.writeFileSync(notice, "changed after manifest validation");
      }
    },
  }), /staged runtime notice checksum mismatch/);
  assert.equal(fs.existsSync(path.join(fixture.home, "venv")), false);
});

test("native layout damage repairs a matching-version backend", async (context) => {
  const mutations: Record<string, (nativeDir: string) => void> = {
    missing: (dir) => fs.rmSync(path.join(dir, "layout-native")),
    corrupt: (dir) => fs.writeFileSync(path.join(dir, "layout-native"), "corrupt"),
    receipt: (dir) => fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({ target: "linux-x64", sha256: "0".repeat(64) })),
    permissions: (dir) => fs.chmodSync(path.join(dir, "layout-native"), 0o644),
  };
  for (const [name, mutate] of Object.entries(mutations)) {
    await context.test(name, async () => {
      const fixture = makeFixture({ native: true });
      await provision(fixture.deps);
      mutate(path.join(fixture.home, "venv", "native"));
      const detected = detect(fixture.deps);
      assert.equal(detected.status, "incomplete");
      assert.equal(detected.installedVersion, "9.9.9");
      const steps: string[] = [];
      await provision({ ...fixture.deps, report: (step) => steps.push(step) });
      assert.ok(steps.includes("create-venv"));
      assert.equal(detect(fixture.deps).status, "healthy");
    });
  }
});

test("a same-version native rebuild updates the paired environment", async () => {
  const fixture = makeFixture({ native: true });
  await provision(fixture.deps);
  writeBundledNative(fixture.extensionRoot, fakeNativeScript("rebuilt"));
  assert.equal(detect(fixture.deps).status, "incomplete");
  await provision(fixture.deps);
  assert.equal(fs.readFileSync(path.join(fixture.home, "venv", "native", "layout-native"), "utf8"), fakeNativeScript("rebuilt"));
  assert.equal(fs.readFileSync(path.join(fixture.home, "venv.prev", "native", "layout-native"), "utf8"), fakeNativeScript());
  await rollback(fixture.deps);
  assert.equal(fs.readFileSync(path.join(fixture.home, "venv", "native", "layout-native"), "utf8"), fakeNativeScript());
  assert.equal(detect(fixture.deps).status, "incomplete", "rollback restored the older native image alongside its venv");
});

test("native layout verification failure preserves the live Python/native pair", async (context) => {
  for (const [name, script] of Object.entries({
    failed: "#!/bin/sh\necho 'cannot load native dependencies' >&2\nexit 1\n",
    protocol: "#!/bin/sh\nprintf 'wrong protocol header' > \"$2\"\n",
    legacy: "#!/bin/sh\nprintf 'OPINPUT2\\002\\000\\000\\000\\000\\000\\000\\000' > \"$2\"\n",
  })) {
    await context.test(name, async () => {
      const fixture = makeFixture({ native: true });
      await provision(fixture.deps);
      const live = path.join(fixture.home, "venv");
      fs.writeFileSync(path.join(live, "pair-marker"), "original");
      writeBundledNative(fixture.extensionRoot, script);
      await assert.rejects(provision(fixture.deps), /native layout verification/);
      assert.equal(fs.readFileSync(path.join(live, "native", "layout-native"), "utf8"), fakeNativeScript());
      assert.equal(fs.readFileSync(path.join(live, "pair-marker"), "utf8"), "original");
      assert.ok(!fs.existsSync(path.join(fixture.home, "venv.prev")), "failed native verification never rotates live");
      assert.equal(detect(fixture.deps).status, "incomplete");
      writeBundledNative(fixture.extensionRoot, fakeNativeScript("repaired"));
      await provision(fixture.deps);
      assert.equal(detect(fixture.deps).status, "healthy");
    });
  }
});

test("corrupt bundled native bytes are rejected without deleting payload or live environment", async () => {
  const fixture = makeFixture({ native: true });
  await provision(fixture.deps);
  const bundledNative = path.join(fixture.bundledDir, "native", "linux-x64", "layout-native");
  fs.writeFileSync(bundledNative, "corrupt bundle");
  assert.equal(detect(fixture.deps).status, "no-payload");
  await assert.rejects(provision(fixture.deps), /bundled native layout checksum mismatch/);
  assert.equal(fs.readFileSync(bundledNative, "utf8"), "corrupt bundle");
  assert.equal(fs.readFileSync(path.join(fixture.home, "venv", "native", "layout-native"), "utf8"), fakeNativeScript());
});

test("a bundled native target mismatch fails before provisioning", async () => {
  const fixture = makeFixture({ native: true });
  writeBundledNative(fixture.extensionRoot, fakeNativeScript(), "linux-arm64");
  assert.equal(detect(fixture.deps).status, "unsupported");
  await assert.rejects(provision(fixture.deps), /native layout target linux-arm64 is unsupported/);
  assert.ok(!fs.existsSync(path.join(fixture.home, "state.json")));
});

test("staging checks the copied native bytes even if the source changes during provisioning", async () => {
  const fixture = makeFixture({ native: true });
  await provision(fixture.deps);
  const source = writeBundledNative(fixture.extensionRoot, fakeNativeScript("updated"));
  await assert.rejects(provision({
    ...fixture.deps,
    report: (step) => {
      if (step === "install-wheel") {
        fs.writeFileSync(source, "changed after initial manifest validation");
      }
    },
  }), /staged native layout checksum mismatch/);
  assert.equal(fs.readFileSync(path.join(fixture.home, "venv", "native", "layout-native"), "utf8"), fakeNativeScript());
  assert.ok(fs.existsSync(source), "staged checksum rejection never deletes the source");
});

test("retry after an interrupted venv swap preserves the paired native rollback image", async () => {
  const fixture = makeFixture({ native: true });
  await provision(fixture.deps);
  fs.renameSync(path.join(fixture.home, "venv"), path.join(fixture.home, "venv.prev"));
  const journalPath = path.join(fixture.home, "state.json");
  const journal = readJournal(journalPath)!;
  journal.in_progress_step = "verify-swap";
  fs.writeFileSync(journalPath, JSON.stringify(journal));
  writeBundledNative(fixture.extensionRoot, fakeNativeScript("updated"));
  await provision(fixture.deps);
  assert.equal(fs.readFileSync(path.join(fixture.home, "venv.prev", "native", "layout-native"), "utf8"), fakeNativeScript());
  await rollback(fixture.deps);
  assert.equal(fs.readFileSync(path.join(fixture.home, "venv", "native", "layout-native"), "utf8"), fakeNativeScript());
});
