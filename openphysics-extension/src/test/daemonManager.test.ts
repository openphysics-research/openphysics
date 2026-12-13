import { EventEmitter } from "node:events";
import { spawn, spawnSync } from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
import test from "node:test";
import assert from "node:assert/strict";
import { tmpDir } from "./backendFixture";
import {
  DaemonConfig,
  DaemonManager,
  canonicalProjectKey,
  fingerprintDigest,
  projectFingerprint,
  readMachineScopedUrlOverride,
} from "../daemonManager";

test("project fingerprint matches the backend implementation byte for byte", () => {
  // Shared vector; the Python side pins the same one in
  // tests/security/health-fingerprint/. If these two ever disagree the
  // extension silently stops recognizing its own daemon, so the agreement is
  // pinned rather than assumed.
  //
  // The vector fixes the digest of an already-canonical key. Pinning a literal
  // path instead would make the two sides disagree off Linux: macOS resolves
  // /tmp to /private/tmp (which only the Python side does for a missing leaf),
  // and Windows adds a drive letter and folds case.
  assert.equal(
    fingerprintDigest(
      "/tmp/openphysics-fingerprint-vector",
      "0123456789abcdef0123456789abcdef",
    ),
    "ffdaeadf41e773f16fc0a208c2cb93fcc8311f4fa01ef72de4be273a297a69ad",
  );
});

test("a project fingerprint is its canonical key hashed under the salt", () => {
  const root = process.cwd();
  const salt = "fedcba9876543210fedcba9876543210";
  assert.equal(
    projectFingerprint(root, salt),
    fingerprintDigest(canonicalProjectKey(root), salt),
  );
});

test("daemon URL override is declared machine-scoped", () => {
  const manifest = JSON.parse(
    fs.readFileSync(path.join(process.cwd(), "package.json"), "utf8")
  );

  assert.equal(
    manifest.contributes.configuration.properties["openphysics.daemon.urlOverride"].scope,
    "machine",
  );
});

test("daemon URL override rejects workspace and folder setting layers", () => {
  assert.equal(
    readMachineScopedUrlOverride({
      globalValue: "  http://127.0.0.1:4567/  ",
    }),
    "http://127.0.0.1:4567/",
  );
  assert.throws(
    () => readMachineScopedUrlOverride({
      globalValue: "http://127.0.0.1:4567",
      workspaceValue: "http://127.0.0.1:7654",
    }),
    /machine-only developer setting/,
  );
  assert.throws(
    () => readMachineScopedUrlOverride({
      workspaceFolderValue: "http://127.0.0.1:7654",
    }),
    /machine-only developer setting/,
  );
});

test("DaemonManager rejects unsafe URL override forms before fetch", async () => {
  const root = makeProjectRoot();
  const invalid = [
    "https://127.0.0.1:4567",
    "http://localhost:4567",
    "http://192.168.1.4:4567",
    "http://127.1:4567",
    "http://127.0.0.1",
    "http://127.0.0.1:0",
    "http://user:secret@127.0.0.1:4567",
    "http://127.0.0.1:4567/project",
    "http://127.0.0.1:4567?project=x",
    "http://127.0.0.1:4567#fragment",
    "http://[::2]:4567",
  ];

  for (const urlOverride of invalid) {
    let fetched = false;
    const manager = new DaemonManager({
      workspaceRoot: root,
      config: { ...defaultConfig(), urlOverride },
      fetchImpl: async () => {
        fetched = true;
        throw new Error("unsafe override reached fetch");
      },
      spawnProcess: (() => {
        throw new Error("invalid override must not fall through to spawn");
      }) as never,
    });

    await assert.rejects(() => manager.connectOrStart(), /URL override/);
    assert.equal(fetched, false, urlOverride);
  }
});

test("DaemonManager accepts exact IPv4 and IPv6 loopback override roots", async () => {
  const root = makeProjectRoot();
  for (const [configured, canonical] of [
    ["http://127.4.5.6:4567/", "http://127.4.5.6:4567"],
    ["http://[::1]:4568", "http://[::1]:4568"],
  ]) {
    const manager = new DaemonManager({
      workspaceRoot: root,
      config: { ...defaultConfig(), urlOverride: configured },
      fetchImpl: async (input, init) => {
        assert.equal(String(input), `${canonical}/health`);
        assert.equal(init?.redirect, "manual");
        return jsonHealth(root);
      },
    });

    const connection = await manager.connectOrStart();

    assert.equal(connection.source, "override");
    assert.equal(connection.baseUrl, canonical);
    assert.equal(connection.initialized, true);
    assert.equal(connection.token, undefined);
  }
});

test("DaemonManager rejects an override whose health serves another project", async () => {
  const root = makeProjectRoot();
  const otherRoot = makeProjectRoot();
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: { ...defaultConfig(), urlOverride: "http://127.0.0.1:4567" },
    fetchImpl: async () => jsonHealth(otherRoot),
  });

  await assert.rejects(
    () => manager.connectOrStart(),
    /health serves a different project/,
  );
});

test("DaemonManager forwards a lock token only to its exact override endpoint", async () => {
  const root = makeProjectRoot();
  writeLock(root, {
    host: "127.0.0.1",
    port: 4567,
    projectRoot: root,
    token: "matching-token",
  });
  const requests: Array<{ path: string; authorization: string | null; redirect?: RequestRedirect }> = [];
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: { ...defaultConfig(), urlOverride: "http://127.0.0.1:4567/" },
    fetchImpl: async (input, init) => {
      const url = new URL(String(input));
      requests.push({
        path: url.pathname,
        authorization: new Headers(init?.headers).get("authorization"),
        redirect: init?.redirect,
      });
      if (url.pathname === "/health") {
        return jsonHealth(root);
      }
      return new Response(JSON.stringify({ nodes: [], edges: [] }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    },
  });

  const connection = await manager.connectOrStart();
  await manager.createClient(connection).graph();

  assert.equal(connection.token, "matching-token");
  assert.deepEqual(requests, [
    { path: "/health", authorization: null, redirect: "manual" },
    { path: "/graph", authorization: "Bearer matching-token", redirect: "error" },
  ]);
});

test("DaemonManager withholds tokens from nonmatching override locks", async () => {
  const root = makeProjectRoot();
  const otherRoot = makeProjectRoot();
  const mismatches = [
    { host: "127.0.0.1", port: 4567, projectRoot: otherRoot },
    { host: "127.0.0.2", port: 4567, projectRoot: root },
    { host: "127.0.0.1", port: 7654, projectRoot: root },
  ];

  for (const mismatch of mismatches) {
    writeLock(root, { ...mismatch, token: "must-not-leak" });
    const authorizations: Array<string | null> = [];
    const manager = new DaemonManager({
      workspaceRoot: root,
      config: { ...defaultConfig(), urlOverride: "http://127.0.0.1:4567" },
      fetchImpl: async (input, init) => {
        authorizations.push(new Headers(init?.headers).get("authorization"));
        if (new URL(String(input)).pathname === "/health") {
          return jsonHealth(root);
        }
        return new Response(JSON.stringify({ nodes: [], edges: [] }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      },
    });

    const connection = await manager.connectOrStart();
    await manager.createClient(connection).graph();

    assert.equal(connection.token, undefined);
    assert.deepEqual(authorizations, [null, null]);
  }
});

test("DaemonManager reuses a healthy daemon lock", async () => {
  const root = makeProjectRoot();
  fs.mkdirSync(path.join(root, ".openphysics"), { recursive: true });
  fs.writeFileSync(path.join(root, ".openphysics", "daemon.json"), JSON.stringify({
    pid: 123,
    port: 4567,
    project_root: root,
    started_at: "2026-04-25T12:00:00Z",
    host: "127.0.0.1"
  }));
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    fetchImpl: async () => new Response(JSON.stringify(healthPayload(root)), { status: 200 })
  });

  const connection = await manager.connectOrStart();

  assert.equal(connection.source, "lock");
  assert.equal(connection.baseUrl, "http://127.0.0.1:4567");
});

for (const [spelling, expected] of [
  [undefined, "127.0.0.1"], [null, "127.0.0.1"], ["", "127.0.0.1"],
  ["localhost", "localhost"], ["LOCALHost", "localhost"], ["127.0.0.2", "127.0.0.2"],
  ["127.255.255.255", "127.255.255.255"], ["::1", "[::1]"],
  ["0.0.0.0", "127.0.0.1"], ["::", "[::1]"],
  ["192.0.2.1", undefined], ["example.invalid", undefined], ["localhost.", undefined],
  ["127.1", undefined], ["127.0.0.01", undefined], ["127.0.0.256", undefined],
  ["0x7f000001", undefined], [" 127.0.0.1", undefined], ["127.0.0.1\n", undefined],
  ["[::1]", undefined], ["0:0:0:0:0:0:0:1", undefined], ["::ffff:127.0.0.1", undefined],
  ["::1%lo", undefined], [false, undefined], [42, undefined], [["localhost"], undefined],
] as const) {
  test(`recorded host ${JSON.stringify(spelling)} uses the loopback rule`, async () => {
    const root = makeProjectRoot();
    writeLock(root, { host: spelling, port: 4567, projectRoot: root, token: "record-token" });
    const requests: Array<[string, string | null]> = [];
    const logged: string[] = [];
    const manager = new DaemonManager({
      workspaceRoot: root,
      config: defaultConfig(),
      appendLine: line => logged.push(line),
      fetchImpl: async (input, init) => {
        requests.push([String(input), new Headers(init?.headers).get("authorization")]);
        return jsonHealth(root);
      },
    });
    if (expected === undefined) {
      const connection = await manager.refreshConnection().catch(() => undefined);
      if (connection) await manager.createClient(connection).graph();
      assert.deepEqual(requests, []);
      assert.equal(connection, undefined);
      assert.match(logged.join("\n"), /host outside the loopback rule/);
      assert.doesNotMatch(logged.join("\n"), /record-token/);
      assert.ok(manager.readLock(), "the refused record remains in place");
    } else {
      await manager.createClient(await manager.refreshConnection()).graph();
      const numeric = expected === "localhost" ? new URL(requests[0][0]).hostname : expected;
      if (expected === "localhost") assert.ok(["[::1]", "127.0.0.1"].includes(numeric));
      assert.deepEqual(requests, [
        [`http://${numeric}:4567/health`, null],
        [`http://${numeric}:4567/graph`, "Bearer record-token"],
      ]);
    }
  });
}

test("the engine record read accepts exactly 64 KiB and refuses a larger record", () => {
  const root = makeProjectRoot();
  writeLock(root, { host: "127.0.0.1", port: 4567, projectRoot: root, token: "record-token" });
  const lockPath = path.join(root, ".openphysics", "daemon.json");
  const record = fs.readFileSync(lockPath);
  const manager = new DaemonManager({ workspaceRoot: root, config: defaultConfig() });
  fs.writeFileSync(lockPath, Buffer.concat([record, Buffer.alloc(64 * 1024 - record.length, " ")]));
  assert.equal(manager.readLock()?.token, "record-token");
  fs.appendFileSync(lockPath, " ");
  assert.equal(manager.readLock(), undefined);
});

test("invalid UTF-8 inside a JSON string makes the engine record unreadable", () => {
  const root = makeProjectRoot();
  writeLock(root, { host: "127.0.0.1", port: 4567, projectRoot: root, token: "record-token" });
  const lockPath = path.join(root, ".openphysics", "daemon.json");
  const record = fs.readFileSync(lockPath);
  record[record.indexOf("record-token")] = 0xff;
  fs.writeFileSync(lockPath, record);
  const manager = new DaemonManager({ workspaceRoot: root, config: defaultConfig() });
  assert.equal(manager.readLock(), undefined);
});

test("the engine record read returns promptly for a FIFO without a writer", {
  skip: process.platform === "win32",
}, () => {
  const root = makeProjectRoot();
  const lockPath = path.join(root, ".openphysics", "daemon.json");
  fs.mkdirSync(path.dirname(lockPath));
  const fifo = spawnSync("mkfifo", [lockPath], { timeout: 2000 });
  assert.equal(fifo.status, 0, String(fifo.stderr));
  const probe = spawnSync(process.execPath, ["-e", `
    const assert = require("node:assert/strict");
    const { DaemonManager } = require(process.argv[1]);
    const manager = new DaemonManager({ workspaceRoot: process.argv[2], config: {} });
    assert.equal(manager.readLock(), undefined);
  `, require.resolve("../daemonManager"), root], { timeout: 3000 });
  assert.ifError(probe.error);
  assert.equal(probe.status, 0, String(probe.stderr));
});

test("DaemonManager refreshes a rotated token from an identity-checked lock", async () => {
  const root = makeProjectRoot();
  const lockPath = path.join(root, ".openphysics", "daemon.json");
  fs.mkdirSync(path.dirname(lockPath), { recursive: true });
  const writeLock = (port: number, token: string) => fs.writeFileSync(
    lockPath,
    JSON.stringify({
      pid: port,
      port,
      project_root: root,
      started_at: `2026-04-25T12:00:${port}Z`,
      host: "127.0.0.1",
      token,
    }),
  );
  writeLock(4567, "old-token");
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    fetchImpl: async () => new Response(JSON.stringify(healthPayload(root)), { status: 200 }),
  });
  await manager.connectOrStart();
  writeLock(7654, "new-token");

  const refreshed = await manager.refreshConnection();

  assert.equal(refreshed.baseUrl, "http://127.0.0.1:7654");
  assert.equal(refreshed.token, "new-token");
});

test("DaemonManager refuses rotated credentials for a different project", async () => {
  const root = makeProjectRoot();
  const otherRoot = makeProjectRoot();
  const lockPath = path.join(root, ".openphysics", "daemon.json");
  fs.mkdirSync(path.dirname(lockPath), { recursive: true });
  fs.writeFileSync(lockPath, JSON.stringify({
    pid: 123,
    port: 4567,
    project_root: root,
    started_at: "2026-04-25T12:00:00Z",
    host: "127.0.0.1",
    token: "new-token",
  }));
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    fetchImpl: async () => new Response(JSON.stringify(healthPayload(otherRoot)), { status: 200 }),
  });

  await assert.rejects(
    () => manager.refreshConnection(),
    /could not be refreshed from a live, matching lock/,
  );
});

test("DaemonManager reuses a healthy daemon lock in authoring mode (marker dir)", async () => {
  const root = makeProjectRoot();
  // Authoring marker → the daemon publishes its lock under the marker dir, NOT
  // `.openphysics/`. The extension must read that path to reconnect.
  fs.mkdirSync(path.join(root, ".openphysics-marker"), { recursive: true });
  fs.writeFileSync(
    path.join(root, ".openphysics-marker", "marker.json"),
    JSON.stringify({ kind: "openphysics-source-root", marker_version: 1 })
  );
  fs.writeFileSync(path.join(root, ".openphysics-marker", "daemon.json"), JSON.stringify({
    pid: 321,
    port: 7654,
    project_root: root,
    started_at: "2026-04-25T12:00:00Z",
    host: "127.0.0.1"
  }));
  // Deliberately NO `.openphysics/daemon.json` (the old hardcoded path).
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    fetchImpl: async () => new Response(JSON.stringify(healthPayload(root)), { status: 200 }),
    // If lockPath() regressed to `.openphysics/`, the lock would be missing and the
    // manager would spawn a duplicate — fail loudly instead.
    spawnProcess: (() => {
      throw new Error("must reconnect to the marker-dir lock, not spawn a duplicate daemon");
    }) as never
  });

  const connection = await manager.connectOrStart();

  assert.equal(connection.source, "lock");
  assert.equal(connection.baseUrl, "http://127.0.0.1:7654");
});

test("DaemonManager starts daemon and parses ready line when no lock is available", async () => {
  const root = makeProjectRoot();
  let capturedArgs: string[] = [];
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    spawnProcess: ((command: string, args: string[]) => {
      assert.equal(command, process.execPath);
      capturedArgs = args;
      const child = fakeChildProcess();
      queueMicrotask(() => {
        child.stdout.emit("data", Buffer.from(
          "OPENPHYSICS_DAEMON_READY {\"host\":\"127.0.0.1\",\"initialized\":true,\"pid\":111,\"port\":45678,\"project_root\":\""
          + root.replace(/\\/g, "\\\\")
          + "\",\"started_at\":\"2026-04-25T12:00:00Z\"}\n"
        ));
      });
      return child;
    }) as never
  });

  const connection = await manager.connectOrStart();

  assert.equal(connection.source, "spawned");
  assert.equal(connection.baseUrl, "http://127.0.0.1:45678");
  assert.deepEqual(capturedArgs.slice(0, 3), ["-P", "-m", "openphysics.daemon"]);
  assert.ok(capturedArgs.includes("--project-root"));
  assert.ok(capturedArgs.includes(root));
  assert.ok(capturedArgs.includes("--idle-timeout-seconds"));
});

for (const fixture of ["newer", "unreadable", "transient"]) {
  test(`the launcher refuses an older engine on a ${fixture} stamp`, async (t) => {
    const interpreter = process.platform === "win32" ? "python" : "python3";
    const located = spawnSync(interpreter, ["-P", "-c", "import sys; print(sys.executable)"], { encoding: "utf8" });
    if (located.status !== 0) {
      t.skip("Python with -P is unavailable");
      return;
    }
    const pythonPath = located.stdout.trim();
    const root = makeProjectRoot();
    fs.mkdirSync(path.join(root, ".openphysics"));
    const packageDir = path.join(root, "fixture", "openphysics");
    fs.mkdirSync(path.join(packageDir, "store"), { recursive: true });
    fs.writeFileSync(path.join(packageDir, "__init__.py"), "");
    fs.writeFileSync(path.join(packageDir, "project.py"), [
      "class ProjectPaths:",
      "    authoring_mode = False",
      "    def __init__(self, root): self.db_path = root / '.openphysics' / 'graph.db'",
    ].join("\n"));
    fs.writeFileSync(path.join(packageDir, "store", "migration.py"), [
      "import sqlite3, pathlib",
      "SCHEMA_VERSION = 5",
      "def stamped_schema_version(db_path):",
      ...(fixture === "transient" ? [
        "    attempt = pathlib.Path('retried')",
        "    if not attempt.exists():",
        "        attempt.touch()",
        "        return None",
      ] : []),
      "    try:",
      "        with sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True) as db:",
      "            return db.execute('PRAGMA user_version').fetchone()[0]",
      "    except sqlite3.Error:",
      "        return None",
    ].join("\n"));
    const leaf = path.join(root, "leaf");
    fs.writeFileSync(leaf, "preserve");
    fs.writeFileSync(path.join(packageDir, "daemon.py"), [
      "from pathlib import Path", "Path('leaf').unlink()", "raise SystemExit(1)",
    ].join("\n"));
    const db = path.join(root, ".openphysics", "graph.db");
    const created = spawnSync(pythonPath, [
      "-P", "-c", "import sqlite3,sys; sqlite3.connect(sys.argv[1]).execute('PRAGMA user_version=6')", db,
    ]);
    assert.equal(created.status, 0, String(created.stderr));
    if (fixture === "unreadable") {
      fs.writeFileSync(db, Buffer.alloc(512, 0xff));
    }

    const output: string[] = [];
    const manager = new DaemonManager({
      workspaceRoot: root,
      config: { ...defaultConfig(), pythonPath },
      appendLine: (line) => output.push(line),
      spawnProcess: ((command: string, args: string[], options: import("node:child_process").SpawnOptions) => spawn(command, args, {
        ...options, env: { ...options?.env, PYTHONPATH: path.dirname(packageDir) },
      })) as typeof spawn,
    });
    await assert.rejects(manager.connectOrStart());
    assert.equal(fs.readFileSync(leaf, "utf8"), "preserve");
    assert.match(output.join("\n"), fixture === "unreadable"
      ? /schema version could not be established/
      : /project uses schema v6.*supports up to v5/);
  });
}

test("a spawned daemon is handed the project root and this extension's version", async () => {
  const root = makeProjectRoot();
  let env: NodeJS.ProcessEnv | undefined;
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    frontendVersion: "0.1.13",
    spawnProcess: ((_command: string, _args: string[], options: { env: NodeJS.ProcessEnv }) => {
      env = options.env;
      const child = fakeChildProcess();
      queueMicrotask(() => child.stdout.emit("data", readyLineFor(root, 45678)));
      return child;
    }) as never
  });

  await manager.connectOrStart();

  assert.equal(env?.OPENPHYSICS_PROJECT_ROOT, root);
  // The frontend half of the (backend, frontend) pair a run is stamped with.
  assert.equal(env?.OPENPHYSICS_FRONTEND_VERSION, "0.1.13");
  assert.equal(env?.PATH, process.env.PATH, "the ambient environment is carried through");
});

test("a daemon spawned without a known frontend version carries no version var", async () => {
  const root = makeProjectRoot();
  let env: NodeJS.ProcessEnv | undefined;
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    spawnProcess: ((_command: string, _args: string[], options: { env: NodeJS.ProcessEnv }) => {
      env = options.env;
      const child = fakeChildProcess();
      queueMicrotask(() => child.stdout.emit("data", readyLineFor(root, 45678)));
      return child;
    }) as never
  });

  await manager.connectOrStart();

  // Absent, not guessed at: the backend records the backend side alone.
  assert.equal("OPENPHYSICS_FRONTEND_VERSION" in (env ?? {}), false);
});

function readyLineFor(root: string, port: number): Buffer {
  return Buffer.from(
    "OPENPHYSICS_DAEMON_READY {\"host\":\"127.0.0.1\",\"initialized\":true,\"pid\":111,\"port\":"
    + String(port)
    + ",\"project_root\":\""
    + root.replace(/\\/g, "\\\\")
    + "\",\"started_at\":\"2026-04-25T12:00:00Z\"}\n"
  );
}

test("a stopped discovery can no longer fall through to a spawn or delete its record", async () => {
  const root = makeProjectRoot();
  writeLock(root, { host: "127.0.0.1", port: 4567, projectRoot: root, token: "record-token" });
  let release!: () => void;
  const controller = new AbortController();
  let spawns = 0;
  const manager = new DaemonManager({
    workspaceRoot: root, config: defaultConfig(),
    fetchImpl: () => new Promise(resolve => { release = () => resolve(new Response("", { status: 503 })); }),
    spawnProcess: (() => { spawns += 1; throw new Error("unexpected spawn"); }) as never,
  });
  const discovering = manager.connectOrStart({ signal: controller.signal, onReady: () => assert.fail() });
  controller.abort();
  release();
  await assert.rejects(discovering, { name: "AbortError" });
  assert.equal(spawns, 0);
  assert.equal(manager.readLock()?.port, 4567);
});

for (const ready of [false, true]) {
  test(`Stop owns a pending child that ${ready ? "reports late readiness" : "exits before readiness"}`, async () => {
    const root = makeProjectRoot();
    const timers = manualTimers();
    const child = fakeChildProcess();
    const controller = new AbortController();
    const requests: string[] = [];
    const manager = new DaemonManager({
      workspaceRoot: root, config: defaultConfig(),
      spawnProcess: (() => child) as never,
      scheduleTimer: timers.scheduleTimer, cancelTimer: timers.cancelTimer,
      fetchImpl: async (input) => {
        requests.push(String(input));
        return new Response('{"ok":true}');
      },
    });
    const starting = manager.startDaemon({ signal: controller.signal, onReady: () => assert.fail() });
    await afterSpawn();
    controller.abort();
    assert.deepEqual(child.signals, ["SIGTERM"]);
    if (ready) child.stdout.emit("data", readyLineFor(root, 45678));
    else child.emit("exit", null, "SIGTERM");
    await assert.rejects(starting);
    assert.deepEqual(requests, ready ? ["http://127.0.0.1:45678/admin/shutdown"] : []);
    assert.equal(manager.spawnInFlight, false);
    if (ready) assert.equal(timers.size, 0, "a ready engine gets to shut down gracefully");
  });
}

test("a daemon that becomes ready inside the grace window is adopted, not killed", async () => {
  // The reported defect: readiness is gated behind startup composition and the
  // workflow audit, so a healthy daemon can exceed the nominal deadline and was
  // reported as a failure while it went on to take over the project.
  const root = makeProjectRoot();
  const timers = manualTimers();
  let child!: ReturnType<typeof fakeChildProcess>;
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    spawnProcess: (() => (child = fakeChildProcess())) as never,
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
  });

  const started = manager.connectOrStart();
  await afterSpawn();
  timers.fireNext(); // startupTimeoutMs expires; grace window opens.
  child.stdout.emit("data", readyLineFor(root, 45678));

  const connection = await started;
  assert.equal(connection.baseUrl, "http://127.0.0.1:45678");
  assert.deepEqual(child.signals, [], "an adopted daemon is never signalled");
  assert.equal(timers.size, 0, "settling clears both the deadline and the grace timer");
});

test("a daemon that never becomes ready is terminated rather than left to seize the project", async () => {
  const root = makeProjectRoot();
  const timers = manualTimers();
  let child!: ReturnType<typeof fakeChildProcess>;
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    spawnProcess: (() => (child = fakeChildProcess())) as never,
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
  });

  const started = manager.connectOrStart();
  await afterSpawn();
  timers.fireNext(); // deadline
  timers.fireNext(); // grace expiry: kill + reject

  await assert.rejects(started, /Timed out waiting for the OpenPhysics engine to start/);
  assert.deepEqual(child.signals, ["SIGTERM"]);

  timers.fireNext(); // escalation
  assert.deepEqual(child.signals, ["SIGTERM", "SIGKILL"], "a child ignoring SIGTERM is escalated");
});

test("a child that dies from SIGTERM is not escalated", async () => {
  // Node reports a signal-terminated child as exitCode === null with the signal
  // in signalCode, so `exitCode` cannot answer "has this child died yet?" for
  // the very case escalation exists to handle. Death is observed through the
  // exit event instead. The fake child mirrors that reporting exactly.
  const root = makeProjectRoot();
  const timers = manualTimers();
  let child!: ReturnType<typeof fakeChildProcess>;
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    spawnProcess: (() => (child = fakeChildProcess())) as never,
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
  });

  const started = manager.connectOrStart();
  await afterSpawn();
  timers.fireNext();
  timers.fireNext();
  await assert.rejects(started);
  assert.deepEqual(child.signals, ["SIGTERM"]);

  // Exactly as the real runtime reports it: no exit code, only a signal. The
  // exit event the escalation listens for is what suppresses the SIGKILL.
  child.emit("exit", null, "SIGTERM");
  assert.equal(child.exitCode, null, "a signal-terminated child never reports an exit code");
  timers.fireNext();
  assert.deepEqual(child.signals, ["SIGTERM"], "a child that died is not signalled again");
});

test("a ready line arriving with the grace expiry keeps the daemon alive", async () => {
  // The settled latch has to win here: a daemon that announces itself in the
  // same tick the window closes is healthy and must not be killed.
  const root = makeProjectRoot();
  const timers = manualTimers();
  let child!: ReturnType<typeof fakeChildProcess>;
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    spawnProcess: (() => (child = fakeChildProcess())) as never,
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
  });

  const started = manager.connectOrStart();
  await afterSpawn();
  timers.fireNext();
  child.stdout.emit("data", readyLineFor(root, 45999));
  timers.fireNext(); // grace expiry fires after the promise already settled

  const connection = await started;
  assert.equal(connection.baseUrl, "http://127.0.0.1:45999");
  assert.deepEqual(child.signals, []);
});

test("the escalation reaches a timed-out child whose successor is already spawned", async () => {
  // The respawn storm: the escalation used to be keyed on `spawnedProcess`, so
  // the moment a successor was spawned the child we had given up on stopped
  // being killable — and went on to publish its lock and evict the daemon the
  // user was working against.
  const root = makeProjectRoot();
  const timers = manualTimers();
  const children: Array<ReturnType<typeof fakeChildProcess>> = [];
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    spawnProcess: (() => {
      const child = fakeChildProcess();
      children.push(child);
      return child;
    }) as never,
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
  });

  const first = manager.connectOrStart();
  await afterSpawn();
  timers.fireNext(); // first spawn's deadline; its grace timer is now pending.
  timers.fireNext(); // grace expiry: SIGTERM + rejection, the pending slot clears.
  await assert.rejects(first);
  assert.deepEqual(children[0].signals, ["SIGTERM"]);

  // The user's Start clears the back-off the failure just armed and spawns a
  // successor while the first child's escalation is still pending.
  manager.resetSpawnBackoff();
  const second = manager.connectOrStart();
  await afterSpawn();
  children[1].stdout.emit("data", readyLineFor(root, 46001));
  await second;

  timers.fireNext(); // the first child's escalation
  assert.deepEqual(
    children[0].signals,
    ["SIGTERM", "SIGKILL"],
    "the child we gave up on is killed whatever generation now owns the field",
  );
  assert.deepEqual(children[1].signals, [], "the live daemon is untouched");
});

test("a second connectOrStart during a pending spawn joins it", async () => {
  const root = makeProjectRoot();
  const timers = manualTimers();
  const children: Array<ReturnType<typeof fakeChildProcess>> = [];
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    spawnProcess: (() => {
      const child = fakeChildProcess();
      children.push(child);
      return child;
    }) as never,
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
  });

  const first = manager.connectOrStart();
  await afterSpawn();
  assert.equal(manager.spawnInFlight, true);
  const second = manager.connectOrStart();
  await afterSpawn();
  assert.equal(children.length, 1, "a spawn already in flight is joined, never doubled");

  children[0].stdout.emit("data", readyLineFor(root, 46011));
  assert.equal((await first).baseUrl, "http://127.0.0.1:46011");
  assert.equal((await second).baseUrl, "http://127.0.0.1:46011");
  assert.equal(manager.spawnInFlight, false);
});

test("a failed spawn backs off, and the user's Start resets it", async () => {
  const root = makeProjectRoot();
  const timers = manualTimers();
  const children: Array<ReturnType<typeof fakeChildProcess>> = [];
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    spawnProcess: (() => {
      const child = fakeChildProcess();
      children.push(child);
      return child;
    }) as never,
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
  });

  const first = manager.connectOrStart();
  await afterSpawn();
  timers.fireNext(); // deadline
  timers.fireNext(); // grace expiry: the spawn fails and the back-off arms
  await assert.rejects(first);
  assert.equal(children.length, 1);

  await assert.rejects(
    () => manager.connectOrStart(),
    /OpenPhysics engine start is backing off for 5 s after a failed start\./,
  );
  assert.equal(children.length, 1, "the back-off refuses before spawning");

  manager.resetSpawnBackoff();
  const retried = manager.connectOrStart();
  await afterSpawn();
  assert.equal(children.length, 2, "Start spawns through the back-off");
  children[1].stdout.emit("data", readyLineFor(root, 46021));
  await retried;
});

test("a grace timer armed before shutdown still terminates its unready child", async () => {
  // dispose() deliberately does not cancel the kill chain: an unready child left
  // running would publish its lock and evict whatever daemon comes next.
  const root = makeProjectRoot();
  const timers = manualTimers();
  let child!: ReturnType<typeof fakeChildProcess>;
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    spawnProcess: (() => (child = fakeChildProcess())) as never,
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
  });

  const started = manager.connectOrStart();
  await afterSpawn();
  timers.fireNext();
  manager.dispose();
  timers.fireNext();

  await assert.rejects(started);
  assert.deepEqual(child.signals, ["SIGTERM"]);
});

test("DaemonManager keeps pre-init daemon connection in memory only", async () => {
  const root = makeProjectRoot();
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    spawnProcess: (() => {
      const child = fakeChildProcess();
      queueMicrotask(() => {
        child.stdout.emit("data", Buffer.from(
          "OPENPHYSICS_DAEMON_READY {\"host\":\"127.0.0.1\",\"initialized\":false,\"pid\":111,\"port\":45679,\"project_root\":\""
          + root.replace(/\\/g, "\\\\")
          + "\",\"started_at\":\"2026-04-25T12:00:00Z\"}\n"
        ));
      });
      return child;
    }) as never
  });

  const connection = await manager.connectOrStart();

  assert.equal(connection.initialized, false);
  assert.equal(connection.baseUrl, "http://127.0.0.1:45679");
  assert.equal(fs.existsSync(path.join(root, ".openphysics")), false);
});

test("DaemonManager refuses a pre-init port the OS reassigned to another workspace", async () => {
  // The pre-init connection is an ephemeral `--port 0` port with no lock on disk
  // to re-verify against, so `/health.project_root` is the only identity
  // evidence. If that daemon exits and the port is handed to another
  // workspace's OpenPhysics daemon, a bare reachability probe would adopt the
  // foreign daemon as this workspace's connection.
  const root = makeProjectRoot();
  const otherRoot = makeProjectRoot();
  let healthRoot = root;
  let spawns = 0;
  let owned!: ReturnType<typeof fakeChildProcess>;
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    fetchImpl: async () => new Response(JSON.stringify({
      ok: true,
      initialized: false,
      ...healthPayload(healthRoot),
      db_path: ".openphysics/graph.db",
    }), { status: 200 }),
    spawnProcess: (() => {
      spawns += 1;
      const port = 45700 + spawns;
      const child = owned = fakeChildProcess();
      queueMicrotask(() => {
        child.stdout.emit("data", Buffer.from(
          "OPENPHYSICS_DAEMON_READY {\"host\":\"127.0.0.1\",\"initialized\":false,\"pid\":111,\"port\":"
          + port
          + ",\"project_root\":\""
          + root.replace(/\\/g, "\\\\")
          + "\",\"started_at\":\"2026-04-25T12:00:00Z\"}\n"
        ));
      });
      return child;
    }) as never,
  });

  const first = await manager.connectOrStart();
  assert.equal(first.baseUrl, "http://127.0.0.1:45701");

  // The pre-init daemon died; that loopback port now answers for another project.
  owned.emit("exit", 0, null);
  healthRoot = otherRoot;
  const second = await manager.connectOrStart();

  assert.equal(spawns, 2, "the foreign daemon was rejected and a fresh one spawned");
  assert.equal(second.baseUrl, "http://127.0.0.1:45702");
});

function defaultConfig(): DaemonConfig {
  // The pythonPath value matters only when startDaemon spawns a real
  // process. Tests that exercise startDaemon supply a stub interpreter
  // path that exists on disk (see the per-test setup).
  return {
    pythonPath: process.execPath,
    startupTimeoutMs: 1000,
    idleTimeoutSeconds: 900
  };
}

function makeProjectRoot(): string {
  return tmpDir("openphysics-extension-test-");
}

function writeLock(
  root: string,
  values: {
    host: unknown;
    port: number;
    projectRoot: string;
    token: string;
  },
): void {
  const lockPath = path.join(root, ".openphysics", "daemon.json");
  fs.mkdirSync(path.dirname(lockPath), { recursive: true });
  fs.writeFileSync(lockPath, JSON.stringify({
    pid: 123,
    port: values.port,
    project_root: values.projectRoot,
    started_at: "2026-08-03T12:00:00Z",
    host: values.host,
    token: values.token,
  }));
}

test("DaemonManager never logs the bearer token from the ready line", async () => {
  const root = makeProjectRoot();
  const secret = "super-secret-daemon-token-value";
  const logged: string[] = [];
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    appendLine: (line: string) => logged.push(line),
    spawnProcess: (() => {
      const child = fakeChildProcess();
      queueMicrotask(() => {
        child.stdout.emit("data", Buffer.from(
          "OPENPHYSICS_DAEMON_READY {\"host\":\"127.0.0.1\",\"initialized\":true,\"pid\":111,\"port\":45678,\"project_root\":\""
          + root.replace(/\\/g, "\\\\")
          + "\",\"started_at\":\"2026-04-25T12:00:00Z\",\"token\":\"" + secret + "\"}\n"
        ));
      });
      return child;
    }) as never
  });

  const connection = await manager.connectOrStart();

  // The token still reaches the client — it is only kept out of the log.
  assert.equal(connection.token, secret);
  assert.ok(logged.length > 0, "the ready line should still be logged");
  for (const line of logged) {
    assert.ok(!line.includes(secret), `token leaked to the output channel: ${line}`);
  }
  assert.ok(
    logged.some((line) => line.includes("<redacted>")),
    "the redacted ready line should still be visible for diagnostics",
  );
});

test("an unparseable ready line is redacted rather than echoed", async () => {
  const root = makeProjectRoot();
  const secret = "another-secret-token";
  const logged: string[] = [];
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    appendLine: (line: string) => logged.push(line),
    spawnProcess: (() => {
      const child = fakeChildProcess();
      queueMicrotask(() => {
        child.stdout.emit("data", Buffer.from(
          `OPENPHYSICS_DAEMON_READY {"token":"${secret}" TRUNCATED\n`
        ));
        queueMicrotask(() => child.emit("exit", 1));
      });
      return child;
    }) as never
  });

  await assert.rejects(() => manager.connectOrStart());
  for (const line of logged) {
    assert.ok(!line.includes(secret), `token leaked to the output channel: ${line}`);
  }
});

/** A `/health` body carrying the identity fingerprint the daemon now serves. */
function healthPayload(projectRoot: string): Record<string, unknown> {
  const salt = "0123456789abcdef0123456789abcdef";
  return {
    ok: true,
    initialized: true,
    fingerprint_salt: salt,
    project_fingerprint: projectFingerprint(projectRoot, salt),
    db_path: ".openphysics/graph.db",
  };
}

function jsonHealth(projectRoot: string): Response {
  return new Response(JSON.stringify(healthPayload(projectRoot)), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

function fakeChildProcess() {
  const child = new EventEmitter() as EventEmitter & {
    stdout: EventEmitter;
    stderr: EventEmitter;
    kill: (signal?: string) => boolean;
    signals: string[];
    exitCode: number | null;
  };
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  child.signals = [];
  // Mirrors the real runtime: a signal-terminated child keeps exitCode === null
  // and reports the signal in signalCode. A double that sets exitCode on kill
  // would hide guards that wrongly treat exitCode as "has this child died".
  child.exitCode = null;
  child.kill = (signal?: string) => {
    child.signals.push(signal ?? "SIGTERM");
    return true;
  };
  return child;
}

/** Drive the ready-line deadline and its grace window without real time. */
function manualTimers() {
  const pending = new Map<number, { fn: () => void; ms: number }>();
  let nextHandle = 1;
  return {
    scheduleTimer: (fn: () => void, ms: number) => {
      const handle = nextHandle++;
      pending.set(handle, { fn, ms });
      return handle;
    },
    cancelTimer: (handle: unknown) => {
      pending.delete(handle as number);
    },
    /** Fire the earliest-registered pending timer. */
    fireNext(): boolean {
      const next = pending.keys().next();
      if (next.done) {
        return false;
      }
      const entry = pending.get(next.value)!;
      pending.delete(next.value);
      entry.fn();
      return true;
    },
    get size(): number {
      return pending.size;
    },
  };
}

/** `connectOrStart` reaches `spawnProcess` only after async lock resolution, so
 * tests must let that settle before driving the ready-line timers. */
async function afterSpawn(): Promise<void> {
  for (let i = 0; i < 10; i += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}


test("setConfig replaces the frozen construction-time config", async () => {
  // The regression: a manager built before the first install froze
  // pythonPath "" and every post-install spawn failed until a window reload.
  const root = makeProjectRoot();
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: { ...defaultConfig(), pythonPath: "" },
    spawnProcess: (() => {
      throw new Error("must not spawn with the empty interpreter");
    }) as never,
  });
  await assert.rejects(() => manager.startDaemon(), /finish|isn't finished/i);

  let spawnedWith: string | undefined;
  (manager as unknown as { spawnProcess: unknown }).spawnProcess = ((cmd: string) => {
    spawnedWith = cmd;
    throw new Error("stop after capturing the interpreter");
  }) as never;
  manager.setConfig({ ...defaultConfig(), pythonPath: process.execPath });
  await assert.rejects(() => manager.startDaemon());
  assert.equal(spawnedWith, process.execPath);
});

// --- Stale-lock disposition ------------------------------------------------
//
// Guards for malformed and foreign records, including the diagnostic in the channel.

interface StaleLockOutcome {
  reused: boolean;
  lockRemoved: boolean;
  logged: string[];
}

async function driveStaleLock(
  lockBody: string,
  fetchImpl: () => Promise<Response>,
  lockProjectRoot?: (root: string) => string,
): Promise<StaleLockOutcome> {
  const root = makeProjectRoot();
  const lockPath = path.join(root, ".openphysics", "daemon.json");
  fs.mkdirSync(path.dirname(lockPath), { recursive: true });
  fs.writeFileSync(lockPath, lockBody.replace("__ROOT__", (lockProjectRoot ?? (r => r))(root)));
  const logged: string[] = [];
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    appendLine: (line: string) => logged.push(line),
    fetchImpl: fetchImpl as never,
    checkProcess: async () => ({ decision: "start", pid: 123, port: null, host: null, started_at: null }),
    spawnProcess: (() => {
      const child = fakeChildProcess();
      queueMicrotask(() => {
        child.stdout.emit("data", Buffer.from(
          "OPENPHYSICS_DAEMON_READY {\"host\":\"127.0.0.1\",\"initialized\":true,\"pid\":222,\"port\":45999,\"project_root\":\""
          + root.replace(/\\/g, "\\\\")
          + "\",\"started_at\":\"2026-04-25T12:01:00Z\"}\n"
        ));
      });
      return child;
    }) as never,
  });

  const connection = await manager.connectOrStart();
  return {
    reused: connection.source === "lock",
    lockRemoved: !fs.existsSync(lockPath),
    logged,
  };
}

/** A lock for this workspace on port 4567, as the daemon publishes it. */
function staleLockBody(overrides: Record<string, unknown> = {}): string {
  return JSON.stringify({
    version: 1,
    pid: 123,
    port: 4567,
    project_root: "__ROOT__",
    started_at: "2026-04-25T12:00:00Z",
    host: "127.0.0.1",
    ...overrides,
  });
}

test("a foreign health reply is reported and the record is left in place", async () => {
  const other = makeProjectRoot();
  const outcome = await driveStaleLock(
    staleLockBody(),
    async () => Response.json({
      fingerprint_salt: "salt",
      project_fingerprint: projectFingerprint(other, "salt"),
    }),
    () => other,
  );

  assert.equal(outcome.reused, false);
  assert.equal(outcome.lockRemoved, false, "another workspace's record is not ours to delete");
  assert.match(outcome.logged.join("\n"), /Another project answered the engine health request/);
});

test("an unreadable lock is reported and left in place", async () => {
  const outcome = await driveStaleLock("{not json at all", async () => {
    throw new Error("the probe must not run for a lock that would not parse");
  });

  assert.equal(outcome.reused, false);
  assert.equal(outcome.lockRemoved, false, "a torn read of a live publish looks the same");
  assert.match(outcome.logged.join("\n"), /could not read the engine record/);
});

test("a lock missing a required field is reported and left in place", async () => {
  const outcome = await driveStaleLock(
    JSON.stringify({ pid: 123, project_root: "__ROOT__", started_at: "2026-04-25T12:00:00Z" }),
    async () => {
      throw new Error("the probe must not run for a lock with no port");
    },
  );

  assert.equal(outcome.reused, false);
  assert.equal(outcome.lockRemoved, false);
  assert.match(
    outcome.logged.join("\n"),
    /engine record .* missing or invalid fields/s,
  );
});

test("a lock carrying keys this extension does not know is still reused", async () => {
  // The record gained `version` on the daemon side; a structural predicate that
  // rejected unknown keys would have made that additive field a breaking one.
  const root = makeProjectRoot();
  const lockPath = path.join(root, ".openphysics", "daemon.json");
  fs.mkdirSync(path.dirname(lockPath), { recursive: true });
  fs.writeFileSync(lockPath, JSON.stringify({
    version: 1,
    pid: 123,
    port: 4567,
    project_root: root,
    started_at: "2026-04-25T12:00:00Z",
    host: "127.0.0.1",
    unknown_future_field: ["anything"],
  }));
  const logged: string[] = [];
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    appendLine: (line: string) => logged.push(line),
    fetchImpl: (async () => new Response(JSON.stringify(healthPayload(root)), { status: 200 })) as never,
  });

  const connection = await manager.connectOrStart();

  assert.equal(connection.source, "lock");
  assert.equal(connection.baseUrl, "http://127.0.0.1:4567");
  assert.deepEqual(logged, []);
});

// ── Stop Engine: the engine is reported stopped only when it is ─────────────
//
// The route answers as soon as it has set the shutdown flag, and the engine
// then holds its own shutdown until the compose pass or environment rebuild
// already writing into the project has settled. `/health` cannot report that:
// uvicorn closes its listening sockets and drains the connections it has
// before it runs the lifespan shutdown where that wait lives, so the port goes
// dark before the wait even starts.

test("an owned child's own exit event is what confirms the engine stopped", async () => {
  const root = makeProjectRoot();
  const timers = manualTimers();
  let child!: ReturnType<typeof fakeChildProcess>;
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    spawnProcess: (() => (child = fakeChildProcess())) as never,
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
  });

  const started = manager.connectOrStart();
  await afterSpawn();
  child.stdout.emit("data", readyLineFor(root, 45678));
  const connection = await started;

  let stopped: boolean | undefined;
  const target = manager.stopTarget(manager.createClient(connection));
  const waiting = manager.waitForStopped(130000, target).then(value => (stopped = value));
  await afterSpawn();
  assert.equal(stopped, undefined, "the engine is not reported stopped while it runs");

  child.emit("exit", 0, null);
  assert.equal(await waiting, true);
  assert.equal(timers.size, 0, "a confirmed stop cancels its own bound");
});

test("an owned child that never exits gives up at the bound rather than hanging", async () => {
  const root = makeProjectRoot();
  const timers = manualTimers();
  let child!: ReturnType<typeof fakeChildProcess>;
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    spawnProcess: (() => (child = fakeChildProcess())) as never,
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
  });

  const started = manager.connectOrStart();
  await afterSpawn();
  child.stdout.emit("data", readyLineFor(root, 45678));
  const connection = await started;

  const target = manager.stopTarget(manager.createClient(connection));
  const waiting = manager.waitForStopped(130000, target);
  timers.fireNext(); // the bound expires
  assert.equal(await waiting, false, "the caller is never left without an answer");
});

function recordedStopTarget(root: string) {
  const lock = JSON.parse(fs.readFileSync(path.join(root, ".openphysics", "daemon.json"), "utf8"));
  return { record: { pid: lock.pid, startedAt: lock.started_at } };
}

test("the unowned path confirms the stop when the engine removes its lock", async () => {
  // `cleanup_lock` unlinks `daemon.json` only when the record there is still
  // this daemon's own, so its disappearance is an exact "this daemon finished
  // its shutdown" signal.
  const root = makeProjectRoot();
  const timers = manualTimers();
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
    spawnProcess: (() => {
      throw new Error("the unowned path must not spawn");
    }) as never,
  });
  writeLock(root, { host: "127.0.0.1", port: 45678, projectRoot: root, token: "t" });

  let stopped: boolean | undefined;
  const waiting = manager.waitForStopped(130000, recordedStopTarget(root)).then(value => (stopped = value));
  timers.fireNext(); // one poll: the record is still there
  await afterSpawn();
  assert.equal(stopped, undefined, "a standing lock is not a stopped engine");

  fs.rmSync(path.join(root, ".openphysics", "daemon.json"));
  timers.fireNext();
  assert.equal(await waiting, true);
});

test("the unowned path confirms the stop when another daemon replaces the lock", async () => {
  // A record a newer daemon published is left in place by the old one, and a
  // takeover is just as terminal for the daemon being stopped.
  const root = makeProjectRoot();
  const timers = manualTimers();
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
    spawnProcess: (() => {
      throw new Error("the unowned path must not spawn");
    }) as never,
  });
  const lockPath = path.join(root, ".openphysics", "daemon.json");
  writeLock(root, { host: "127.0.0.1", port: 45678, projectRoot: root, token: "t" });

  let stopped: boolean | undefined;
  const waiting = manager.waitForStopped(130000, recordedStopTarget(root)).then(value => (stopped = value));
  timers.fireNext();
  await afterSpawn();
  assert.equal(stopped, undefined);

  fs.writeFileSync(lockPath, JSON.stringify({
    pid: 999,
    port: 45999,
    project_root: root,
    started_at: "2026-08-03T13:00:00Z",
    host: "127.0.0.1",
    token: "t2",
  }));
  timers.fireNext();
  assert.equal(await waiting, true);
});

test("the unowned path answers at once when there is no lock to release", async () => {
  const root = makeProjectRoot();
  const timers = manualTimers();
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
    spawnProcess: (() => {
      throw new Error("the unowned path must not spawn");
    }) as never,
  });

  assert.equal(await manager.waitForStopped(130000, { record: { pid: 123, startedAt: "2026-04-03T14:30:00Z" } }), true);
  assert.equal(timers.size, 0, "nothing is scheduled for an engine already gone");
});

test("the unowned path gives up at the bound with the lock still standing", async () => {
  const root = makeProjectRoot();
  const timers = manualTimers();
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
    spawnProcess: (() => {
      throw new Error("the unowned path must not spawn");
    }) as never,
  });
  writeLock(root, { host: "127.0.0.1", port: 45678, projectRoot: root, token: "t" });

  // The bound is spent one poll interval per tick, so a short bound expires in
  // a countable number of polls rather than needing a second racing timer.
  const waiting = manager.waitForStopped(500, recordedStopTarget(root));
  timers.fireNext();
  timers.fireNext();
  assert.equal(await waiting, false);
  assert.equal(timers.size, 0, "an expired wait schedules nothing further");
});

test("an unreadable generation does not confirm the stopped engine departed", async () => {
  const root = makeProjectRoot();
  const timers = manualTimers();
  const manager = new DaemonManager({
    workspaceRoot: root,
    config: defaultConfig(),
    scheduleTimer: timers.scheduleTimer,
    cancelTimer: timers.cancelTimer,
  });
  writeLock(root, { host: "127.0.0.1", port: 45678, projectRoot: root, token: "t" });
  const target = recordedStopTarget(root);
  fs.writeFileSync(path.join(root, ".openphysics", "daemon.json"), '{"pid":999,"started_at":"invalid"}');

  const waiting = manager.waitForStopped(250, target);
  timers.fireNext();
  assert.equal(await waiting, false);
  assert.equal(timers.size, 0);
});

test("an engine launch that rejects -P reports the Python version requirement", async () => {
  const manager = new DaemonManager({
    workspaceRoot: makeProjectRoot(),
    config: defaultConfig(),
    spawnProcess: (() => {
      const child = fakeChildProcess();
      queueMicrotask(() => {
        child.stderr.emit("data", Buffer.from("Unknown option: -P\n"));
        child.emit("exit", 2, null);
      });
      return child;
    }) as never,
  });
  await assert.rejects(manager.connectOrStart(), /pythonPath.*rejected -P.*requires Python 3\.12/);
});
