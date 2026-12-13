import assert from "node:assert/strict";
import childProcess, { spawn } from "node:child_process";
import * as dns from "node:dns/promises";
import { EventEmitter, once } from "node:events";
import * as fs from "node:fs";
import * as path from "node:path";
import { PassThrough } from "node:stream";
import { setTimeout as delay } from "node:timers/promises";
import test from "node:test";
import { runInNewContext } from "node:vm";
import ts from "typescript";
import { DaemonManager, projectFingerprint } from "../daemonManager";
import { DaemonClientLifecycle, LifecycleTaskRunner, classifyRestartFailure, refreshExtensionState, type EventStreamClient } from "../extensionCore";
import type { BackendClient } from "../backendClient";
import { runEngineCheck, type CheckAnswer, type EngineCheck, type LookupFailure } from "../engineCheck";
import { ExtensionState, formatError } from "../state";
import type { DaemonConnection } from "../types";
import { tmpDir } from "./backendFixture";

const extension = fs.readFileSync(path.resolve("src/extension.ts"), "utf8");
const commandSource = extension.slice(extension.indexOf("async function startDaemon()"),
  extension.indexOf("/** How long the extension gives"))
  + extension.slice(extension.indexOf("async function startFreshDaemon("), extension.indexOf("async function getClient("));
const commands = ts.transpile(commandSource);
const python = path.resolve("..", ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");

function fixture(root = tmpDir()) {
  const recordPath = path.join(root, ".openphysics", "daemon.json");
  fs.mkdirSync(path.dirname(recordPath), { recursive: true });
  const record = { pid: process.pid, port: 43210, host: "127.0.0.1", project_root: root,
    started_at: "2026-04-03T14:30:00Z", token: "test-credential" };
  const publish = (fields: Record<string, unknown> = {}) =>
    fs.writeFileSync(recordPath, JSON.stringify({ ...record, ...fields }));
  publish();
  const args: EngineCheck[] = [];
  const urls: string[] = [];
  const logs: string[] = [];
  const children: EventEmitter[] = [];
  const healthy = () => ({ fingerprint_salt: "salt", project_fingerprint: projectFingerprint(root, "salt") });
  const control = {
    initialized: true,
    response: async (_url: string, _signal?: AbortSignal | null, _init?: RequestInit) =>
      new Response("", { status: 503 }),
    check: async (_call: EngineCheck): Promise<CheckAnswer> =>
      ({ ...record, decision: "unresponsive" }),
  };
  function manager(real = false, interpreter = python) {
    return new DaemonManager({
      workspaceRoot: root, frontendVersion: "fixture",
      config: { pythonPath: interpreter, startupTimeoutMs: 200, idleTimeoutSeconds: 30 },
      appendLine: line => logs.push(line),
      fetchImpl: (url, init) => {
        urls.push(String(url));
        return control.response(String(url), init?.signal, init);
      },
      checkProcess: real ? undefined : async call => {
        args.push(call);
        return control.check(call);
      },
      spawnProcess: (() => {
        const child = Object.assign(new EventEmitter(), { stdout: new EventEmitter(), stderr: new EventEmitter(),
          pid: process.pid, kill() { assert.fail("unexpected engine signal"); } });
        children.push(child);
        queueMicrotask(() => child.stdout.emit("data", Buffer.from("OPENPHYSICS_DAEMON_READY " + JSON.stringify({
          host: "127.0.0.1", port: 43211, initialized: control.initialized, token: "child-token",
        }) + "\n")));
        return child;
      }) as never,
    });
  }
  return { root, recordPath, record, publish, args, urls, logs, children, healthy, control, manager };
}

type Entry = "discovery" | "Start" | "Restart" | "fresh";

async function enter(entry: Entry, manager: DaemonManager) {
  if (entry === "discovery") return (await manager.connectOrStart()).source;
  const daemonClient = new DaemonClientLifecycle();
  const state = new ExtensionState();
  const errors: string[] = [];
  let chosen: DaemonConnection | undefined;
  const call = { Start: "startDaemon()", Restart: "restartDaemon()", fresh: "startFreshDaemon()" }[entry];
  await runInNewContext(commands + "\n" + call, {
    daemonClient, state, manager, engineStoppedByUser: false, engineStopping: false,
    ENGINE_RESTARTED_MESSAGE: "restarted", formatError, classifyRestartFailure,
    treeProvider: { refresh() {} }, renderStatus() {},
    output: undefined, hostStateCoordinator: undefined, skillDiagnosticsCoordinator: undefined,
    vscode: { window: { showInformationMessage() {}, showErrorMessage: (msg: string) => errors.push(msg) } },
    lifecycleRunner: { runRestart: (task: Function) => task(async (connection?: DaemonConnection) => {
      chosen = connection;
      if (chosen) daemonClient.replaceClient(manager.createClient(chosen));
    }, () => true) },
  });
  if (errors.length) {
    assert.ok(errors[0].includes(state.snapshot().lastError!));
    throw new Error(errors[0]);
  }
  return chosen?.source;
}

for (const entry of ["discovery", "Start", "Restart", "fresh"] as const) {
  for (const [decision, outcome, expected] of [
    ["unresponsive", "unclear", /did not answer/], ["other", "other", /Another project answered/],
    ["stopping", "refused", /may be shutting down/], ["stopping_changed", "refused", /after its record changed/],
    ["uninspectable", "unclear", /verify the command line/], ["unreadable", "unclear", /could not read/],
    ["off_loopback", "unclear", /sent no request there/], ["invalid_host", "unclear", /invalid host/],
    ["no_port", "no_port", /no usable port/],
  ] as const) {
    test(`${entry} reports ${decision} and preserves the record`, async () => {
      const f = fixture();
      if (outcome === "other") f.control.response = async () => Response.json({ ...f.healthy(), project_fingerprint: "界" });
      if (outcome === "refused") f.control.response = async () => {
        throw new TypeError("fetch failed", { cause: Object.assign(new Error(), { code: "ECONNREFUSED" }) });
      };
      if (decision === "off_loopback") f.publish({ host: "example.invalid" });
      if (decision === "invalid_host") f.publish({ host: [] });
      if (decision === "no_port") f.publish({ port: 0 });
      const before = fs.readFileSync(f.recordPath);
      f.control.check = async () => ({ ...f.record, decision, port: decision === "no_port" ? 0 : f.record.port,
        host: decision === "off_loopback" ? "example.invalid" : f.record.host, detail: "command line" });
      await assert.rejects(enter(entry, f.manager()), error => {
        assert.match(String(error), expected);
        assert.match(String(error), new RegExp(`PID ${process.pid}, port ${decision === "no_port" ? 0 : f.record.port}`));
        if (["other", "no_port", "invalid_host", "off_loopback", "stopping_changed"].includes(decision)) {
          assert.doesNotMatch(String(error), /daemon stop/);
        }
        return true;
      });
      assert.deepEqual(f.args.map(call => call.outcome), [outcome]);
      if (["off_loopback", "invalid_host", "no_port"].includes(decision)) assert.deepEqual(f.urls, []);
      assert.deepEqual(fs.readFileSync(f.recordPath), before);
      assert.equal(f.children.length, 0);
    });
  }

  test(`${entry === "discovery" ? "guard: " : ""}${entry} uses the answering generation without a checker`, async () => {
    const f = fixture();
    f.control.response = async () => Response.json(f.healthy());
    const replacing = entry === "Restart" || entry === "fresh";
    assert.equal(await enter(entry, f.manager()), replacing ? "spawned" : "lock");
    assert.equal(f.children.length, Number(replacing));
    assert.deepEqual(f.args, []);
  });

  test(`${entry} starts once after absence is established`, async () => {
    const f = fixture();
    f.control.check = async () => ({ ...f.record, decision: "start" });
    assert.equal(await enter(entry, f.manager()), "spawned");
    assert.equal(f.args.length, 1);
    assert.ok(fs.existsSync(f.recordPath));
  });
}

for (const [name, response, outcome] of [
  ["201", (f) => Response.json(f.healthy(), { status: 201 }), "unclear"],
  ["junk", () => Response.json({}), "unclear"],
  ["invalid UTF-8", () => new Response(Buffer.from([0xff])), "unclear"],
  ["oversized", (f) => new Response(JSON.stringify(f.healthy()).padEnd(65537)), "unclear"],
  ["unpaired salt", (f) => Response.json({ fingerprint_salt: "\ud800",
    project_fingerprint: projectFingerprint(f.root, "\ud800") }), "other"],
] as Array<[string, (f: ReturnType<typeof fixture>) => Response, LookupFailure]>) {
  test(`${name} health checks the process and credential refresh only reads`, async () => {
    const f = fixture();
    f.control.response = async () => response(f);
    const manager = f.manager();
    await assert.rejects(manager.refreshConnection());
    assert.ok(fs.existsSync(f.recordPath));
    await assert.rejects(manager.connectOrStart(), /did not answer/);
    assert.deepEqual(f.args.map(call => call.outcome), [outcome]);
    assert.equal(f.children.length, 0);
  });
}

for (const decision of ["changed", "start"] as const) {
  test(`re-read the record after ${decision} before launching`, async () => {
    const f = fixture();
    f.control.response = async url => url.includes(":43111/") ? Response.json(f.healthy()) : new Response("{}");
    f.control.check = async () => {
      f.publish({ port: 43111 });
      return { ...f.record, decision }; // Deliberately gives no usable replacement endpoint.
    };
    assert.equal((await f.manager().connectOrStart()).baseUrl, "http://127.0.0.1:43111");
    assert.equal(f.children.length, 0);
  });
}

test("a surviving stopping process allows only attachment to a replacement", async () => {
  const f = fixture();
  f.control.response = async url => url.includes(":43111/") ? Response.json(f.healthy()) : new Response("{}");
  f.control.check = async () => {
    f.publish({ port: 43111 });
    return { ...f.record, decision: "stopping_changed" };
  };
  assert.equal((await f.manager().connectOrStart()).source, "lock");
  assert.equal(f.children.length, 0);
});

test("an unreadable record is checked as indeterminate", { skip: process.platform === "win32" || process.getuid?.() === 0 }, async () => {
  const f = fixture();
  fs.chmodSync(f.recordPath, 0);
  try {
    f.control.check = async () => ({ ...f.record, decision: "unreadable", detail: "Permission denied" });
    await assert.rejects(f.manager().connectOrStart(), /could not read.*Permission denied/);
    assert.equal(f.args[0].outcome, "indeterminate");
    assert.equal(f.args[0].record, null);
    assert.deepEqual(f.urls, []);
  } finally { fs.chmodSync(f.recordPath, 0o600); }
});

test("a live pre-init child keeps its place through failed health", async () => {
  const f = fixture();
  fs.unlinkSync(f.recordPath);
  f.control.initialized = false;
  const manager = f.manager();
  await manager.connectOrStart();
  await assert.rejects(manager.connectOrStart(), /PID .*port 43211.*still running/);
  assert.equal(f.children.length, 1);
  f.children[0].emit("exit", 0);
  assert.equal((await manager.connectOrStart()).source, "spawned");
});

test("guard: the repository interpreter permits a start over an unrelated live PID", async () => {
  const f = fixture();
  // This Node test process is alive but is positively not a serving engine.
  assert.equal((await f.manager(true).connectOrStart()).source, "spawned");
  assert.deepEqual(JSON.parse(fs.readFileSync(f.recordPath, "utf8")), f.record);
  assert.equal(f.children.length, 1);
});

test("state read after an explicit command cannot launch again", async () => {
  const f = fixture();
  const connection: DaemonConnection = { baseUrl: "http://127.0.0.1:43210", source: "lock" };
  f.control.response = async () => Response.json({ ...f.healthy(), initialized: false });
  const result = await refreshExtensionState(f.manager(), new ExtensionState(), () => {}, undefined, undefined, connection);
  assert.ok(result.client);
  assert.equal(f.urls.length, 1);
});

for (const action of ["reset", "terminate"] as const) {
  test(`${action} aborts the HTTP request and fences its late result`, async () => {
    const f = fixture();
    const lifecycle = new DaemonClientLifecycle();
    let signal: AbortSignal | null | undefined;
    let finish!: (value: Response) => void;
    f.control.response = (_url, received) => new Promise(resolve => { signal = received; finish = resolve; });
    const running = f.manager().connectOrStart(lifecycle.startupScope());
    lifecycle[action]();
    finish(new Response("{}"));
    await assert.rejects(running);
    assert.ok(signal?.aborted);
    assert.equal(f.children.length, 0);
    assert.equal(f.args.length, 0);
  });
}

test("Start under an override only attaches", async () => {
  const f = fixture();
  const manager = f.manager();
  manager.setConfig({ urlOverride: "http://127.0.0.1:43300", pythonPath: python, startupTimeoutMs: 200, idleTimeoutSeconds: 30 });
  f.control.response = async () => Response.json(f.healthy());
  assert.equal(await enter("Start", manager), "override");
  f.control.response = async () => new Response("", { status: 503 });
  await assert.rejects(enter("Start", manager), /503/);
  assert.equal(f.children.length, 0);
  assert.deepEqual(f.args, []);
});

test("a replacement published during healthy restart discovery gets its own decision", async () => {
  const f = fixture();
  f.control.response = async url => {
    if (url.includes(":43210/")) {
      f.publish({ port: 43212 });
      return Response.json(f.healthy());
    }
    return new Response("{}");
  };
  await assert.rejects(enter("Restart", f.manager()), /did not answer/);
  assert.equal(f.children.length, 0);
  assert.equal(f.args[0].record?.port, 43212);
});

test("the heartbeat shows the refusal once and defers to the open dashboard", async () => {
  const tick = extension.slice(extension.indexOf("async function tickConnection"), extension.indexOf("export function deactivate"));
  const state = new ExtensionState();
  const daemonClient = new DaemonClientLifecycle();
  const logs: string[] = [];
  const notices: string[] = [];
  const message = "A live process refused the connection.";
  const context = {
    manager: {}, state, daemonClient, engineStoppedByUser: false, treeProvider: {},
    daemonDownNotified: false, dashboardPanel: { isOpen: true }, sawInitializedResearchProject: true,
    output: { appendLine: (line: string) => logs.push(line) }, formatError, SSE_STALE_MS: 10000,
    refresh: async () => state.markDisconnected(new Error(message)),
    vscode: { window: { showWarningMessage: (line: string) => notices.push(line) } },
  };
  const failed = { streamEvents: async () => {}, health: async () => { throw new Error("gone"); } };
  daemonClient.replaceClient(failed);
  daemonClient.startEvents(failed, () => {}, () => {});
  const run = () => runInNewContext(ts.transpile(tick + "\ntickConnection()"), context);
  await run();
  assert.deepEqual(notices, []);
  assert.doesNotMatch(logs.join("\n"), /respawning/);
  context.dashboardPanel.isOpen = false;
  await run();
  await run();
  assert.deepEqual(notices, [message]);
});

const standInUnavailable = process.platform === "win32" && "the interpreter stand-in uses a POSIX shebang";

function interpreter(root: string, program: string): string {
  const filename = path.join(root, "test interpreter");
  fs.writeFileSync(filename, "#!" + python + "\nimport json, os, sys, time\n" + program, { mode: 0o700 });
  return filename;
}

const startLine = 'json.dumps(dict(version=1, decision="start", pid=os.getppid(), port=43210, host="127.0.0.1", started_at="2026-04-03T14:30:00Z"))';

for (const [label, program] of [
  ["older installation", "pass"],
  ["malformed JSON", 'print("{")'],
  ["unknown version", "print(" + startLine + '.replace(\'"version": 1\', \'"version": 2\'))'],
  ["missing fields", 'print(\'{"version":1,"decision":"start"}\')'],
  ["two lines", "print(" + startLine + ")\nprint()"],
  ["unknown decision", "line=json.loads(" + startLine + ")\nline['decision']='retry'\nprint(json.dumps(line))"],
  ["invalid field type", "line=json.loads(" + startLine + ")\nline['pid']=True\nprint(json.dumps(line))"],
  ["wrong generation", "line=json.loads(" + startLine + ")\nline['pid']=1\nprint(json.dumps(line))"],
  ["nonzero exit", "print(" + startLine + ")\nsys.exit(1)"],
  ["excess stdout", 'print(" " * 65537 + ' + startLine + ")"],
  ["excess stderr", 'print("x" * 65537, file=sys.stderr)\nprint(' + startLine + ")"],
  ["late exit after start line", "print(" + startLine + ", flush=True)\ntime.sleep(30)"],
] as const) {
  test(`checker refuses ${label}`, { skip: standInUnavailable }, async () => {
    const f = fixture();
    const exe = interpreter(f.root, program);
    await assert.rejects(f.manager(true, exe).connectOrStart(), /could not check.*openphysics.daemon.pythonPath.*Install or Update.*Show Output/);
    assert.ok(fs.existsSync(f.recordPath));
    assert.equal(f.children.length, 0);
  });
}

test("a missing checker interpreter refuses with repair guidance", async () => {
  const f = fixture();
  await assert.rejects(f.manager(true, path.join(f.root, "absent")).connectOrStart(), /ENOENT.*Install or Update.*Show Output/);
  assert.ok(fs.existsSync(f.recordPath));
});

test("the checker receives the engine environment and just the generation through EOF", { skip: standInUnavailable }, async () => {
  const f = fixture();
  const exe = interpreter(f.root, [
    'args = sys.argv[1:]',
    'assert args[:6] == ["-P", "-m", "openphysics.daemon_runtime", os.getcwd(), os.path.join(os.getcwd(), ".openphysics", "daemon.json"), "unclear"]',
    'assert 0 < int(args[6]) - time.time()*1000 <= 10000',
    'assert os.environ["OPENPHYSICS_FRONTEND_VERSION"] == "fixture"',
    'assert os.environ["OPENPHYSICS_PROJECT_ROOT"] == os.getcwd()',
    'assert json.load(sys.stdin) == {k:v for k,v in json.load(open(args[4])).items() if k != "token"}',
    'print("test diagnostic", file=sys.stderr)',
    'print(' + startLine + ')',
  ].join("\n"));
  assert.equal((await f.manager(true, exe).connectOrStart()).source, "spawned");
  assert.ok(f.logs.includes("test diagnostic"));
});

test("the checker uses the installed package when the workspace has an openphysics folder", async () => {
  const f = fixture();
  const pkg = path.join(f.root, "openphysics");
  fs.mkdirSync(pkg);
  fs.writeFileSync(path.join(pkg, "__init__.py"), "");
  fs.writeFileSync(path.join(pkg, "daemon_runtime.py"), "raise SystemExit(29)\n");
  assert.equal((await f.manager(true).connectOrStart()).source, "spawned");
  assert.equal(f.children.length, 1);
});

async function waitForPublishedPid(file: string, signal: AbortSignal): Promise<number> {
  while (!fs.existsSync(file)) await delay(10, undefined, { signal });
  const marker = fs.readFileSync(file, "utf8");
  assert.match(marker, /^[1-9]\d*$/);
  return Number(marker);
}

for (const action of ["reset", "terminate"] as const) {
  test(`${action} reaps the checking child before it can authorize a start`, { skip: standInUnavailable, timeout: 30_000 }, async (t) => {
    const f = fixture();
    const lifecycle = new DaemonClientLifecycle();
    const pidFile = path.join(f.root, "checker.pid");
    const exe = interpreter(f.root, [
      "from pathlib import Path",
      'marker = Path("checker.pid.tmp")',
      "marker.write_text(str(os.getpid()))",
      'marker.replace("checker.pid")',
      "time.sleep(30)",
    ].join("\n"));
    const manager = f.manager(true, exe);
    const pending = manager.connectOrStart(lifecycle.startupScope()).then(() => false, () => true);
    let pid: number;
    try {
      pid = await waitForPublishedPid(pidFile, t.signal);
    } finally {
      lifecycle[action]();
      if (action === "terminate") await manager.dispose();
      else await manager.waitForChecks();
    }
    assert.ok(await pending);
    assert.throws(() => process.kill(pid, 0), { code: "ESRCH" });
    assert.equal(f.children.length, 0);
  });
}

test("an engine first recorded during a no-record lookup is adopted", async () => {
  const f = fixture();
  fs.unlinkSync(f.recordPath);
  f.control.response = async () => Response.json(f.healthy());
  const pending = f.manager().connectOrStart();
  f.publish();
  assert.equal((await pending).source, "lock");
  assert.equal(f.children.length, 0);
});

test("guard: exactly 64 KiB with two matching strings attaches without an interpreter", async () => {
  const f = fixture();
  f.control.response = async () => new Response(JSON.stringify(f.healthy()).padEnd(65536));
  assert.equal((await f.manager(false, "").connectOrStart()).source, "lock");
  assert.deepEqual(f.args, []);
});

test("guard: window close leaves an already announced engine serving", async () => {
  const f = fixture();
  fs.unlinkSync(f.recordPath);
  const lifecycle = new DaemonClientLifecycle();
  const manager = f.manager();
  await manager.connectOrStart(lifecycle.startupScope());
  lifecycle.terminate();
  await manager.dispose();
  assert.deepEqual(f.urls, []);
});

test("a healthy pre-init replacement waits for the owned child's exit", async () => {
  const f = fixture();
  fs.unlinkSync(f.recordPath);
  f.control.initialized = false;
  const manager = f.manager();
  await manager.connectOrStart();
  f.control.response = async url => url.endsWith("/health") ? Response.json(f.healthy()) : Response.json({ ok: true });
  const pending = manager.startDaemon();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(f.urls.map(url => new URL(url).pathname), ["/health", "/admin/shutdown"]);
  assert.equal(f.children.length, 1);
  f.children[0].emit("exit", 0);
  assert.equal((await pending).source, "spawned");
  assert.equal(f.children.length, 2);
});

test("a foreign pre-init reply calls for checking the owned process", async () => {
  const f = fixture();
  fs.unlinkSync(f.recordPath);
  f.control.initialized = false;
  const manager = f.manager();
  await manager.connectOrStart();
  f.control.response = async () => Response.json({ ...f.healthy(), project_fingerprint: "foreign" });
  await assert.rejects(manager.startDaemon(), err => {
    assert.match(String(err), /Another project.*PID .*port 43211/);
    assert.doesNotMatch(String(err), /Stop Engine|daemon stop/);
    return true;
  });
  assert.equal(f.children.length, 1);
});

test("expiry after a changed decision cannot renew the lookup or authorize a start", async t => {
  const f = fixture();
  let now = performance.now();
  t.mock.method(performance, "now", () => now);
  f.control.check = async call => {
    now = call.deadline + 1;
    return { ...f.record, decision: "changed" };
  };
  await assert.rejects(f.manager().connectOrStart(), /record changed.*PID .*port 43210.*Try again/);
  assert.equal(f.args.length, 1);
  assert.equal(f.children.length, 0);
});

test("no engine starts until the checker releases a refused port", async () => {
  const f = fixture();
  f.control.response = async () => { throw Object.assign(new Error(), { code: "ECONNREFUSED" }); };
  let release!: () => void;
  f.control.check = () => new Promise(resolve => { release = () => resolve({ ...f.record, decision: "start" }); });
  const result = f.manager().connectOrStart();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.children.length, 0);
  assert.equal(f.args[0].outcome, "refused");
  release();
  assert.equal((await result).source, "spawned");
});

async function servingStandIn(f: ReturnType<typeof fixture>, t: { after: (fn: () => Promise<void>) => void }) {
  const parent = tmpDir();
  const pkg = path.join(parent, "openphysics");
  fs.mkdirSync(pkg);
  fs.writeFileSync(path.join(pkg, "__init__.py"), "");
  fs.writeFileSync(path.join(pkg, "daemon.py"), "import time\nprint('ready', flush=True)\ntime.sleep(30)\n");
  const child = spawn(python, ["-P", "-m", "openphysics.daemon", "--project-root", f.root], {
    cwd: parent, env: { ...process.env, PYTHONPATH: parent }, stdio: ["ignore", "pipe", "ignore"],
  });
  const exited = once(child, "exit");
  const stop = async () => {
    if (child.exitCode === null && child.signalCode === null) child.kill();
    await exited;
  };
  t.after(stop);
  await Promise.race([once(child.stdout, "data"), exited.then(() => { throw new Error("stand-in exited"); })]);
  const record = { ...f.record, pid: child.pid!, started_at: new Date().toISOString() };
  f.publish(record);
  return { record, stop };
}

test("a removed record cannot release a live engine on this or the next discovery", async t => {
  const f = fixture();
  const child = await servingStandIn(f, t);
  f.control.response = async () => {
    fs.unlinkSync(f.recordPath);
    return new Response("", { status: 503 });
  };
  const manager = f.manager(true);
  for (let attempt = 0; attempt < 2; attempt++) {
    await assert.rejects(manager.connectOrStart(), /still running after its record changed/);
    assert.equal(f.children.length, 0);
  }
  await child.stop();
  assert.equal((await manager.connectOrStart()).source, "spawned");
});

test("guard: the real checker reports stopping for a serving stand-in that refuses", async t => {
  const f = fixture();
  const { record } = await servingStandIn(f, t);
  const answer = await runEngineCheck({ root: f.root, recordPath: f.recordPath, record,
    pythonPath: python, env: process.env, outcome: "refused", deadline: performance.now() + 200,
    signal: new AbortController().signal, appendLine() {} });
  assert.equal(answer.decision, "stopping");
  assert.equal(answer.pid, record.pid);
});

test("a surviving old PID allows an attach-only lookup even after the checker deadline", async t => {
  const f = fixture();
  let now = performance.now();
  t.mock.method(performance, "now", () => now);
  f.control.response = async url => url.includes(":43111/") ? Response.json(f.healthy()) : new Response("{}");
  f.control.check = async check => {
    f.publish({ port: 43111 });
    now = check.deadline + 1;
    return { ...f.record, decision: "stopping_changed" };
  };
  assert.equal((await f.manager().connectOrStart()).source, "lock");
  assert.equal(f.children.length, 0);
});

test("the real entry accepts the Unicode project root under an ANSI pipe encoding", async () => {
  const f = fixture(path.join(tmpDir(), "théorie-🔭"));
  const reply = await runEngineCheck({ root: f.root, recordPath: f.recordPath, record: f.record,
    pythonPath: python, env: { ...process.env, PYTHONIOENCODING: "cp1252" }, outcome: "unclear",
    deadline: performance.now(), signal: new AbortController().signal, appendLine() {} });
  assert.equal(reply.decision, "start");
});

test("checker input escapes every non-ASCII UTF-16 unit on the wire", { skip: standInUnavailable }, async () => {
  const f = fixture(path.join(tmpDir(), "étude-🔭"));
  const exe = interpreter(f.root, 'raw=sys.stdin.buffer.read()\nassert raw.isascii()\nassert json.loads(raw)["project_root"]==os.getcwd()\nprint(' + startLine + ')');
  assert.equal((await f.manager(true, exe).connectOrStart()).source, "spawned");
});

for (const action of ["reset", "terminate"] as const) {
  test(`${action} closes inherited checker pipes and stops the wrapper group promptly`, { skip: standInUnavailable, timeout: 30_000 }, async (t) => {
    const f = fixture();
    const exe = interpreter(f.root, [
      "import subprocess",
      "from pathlib import Path",
      'p=subprocess.Popen([sys.executable, "-c", "import time; time.sleep(4)"])',
      'marker = Path("wrapper-child.pid.tmp")',
      "marker.write_text(str(p.pid))",
      'marker.replace("wrapper-child.pid")',
      "p.wait()",
    ].join("\n"));
    const manager = f.manager(true, exe);
    const lifecycle = new DaemonClientLifecycle();
    const check = manager.connectOrStart(lifecycle.startupScope()).then(() => false, () => true);
    const file = path.join(f.root, "wrapper-child.pid");
    let pid: number;
    let start: number;
    try {
      pid = await waitForPublishedPid(file, t.signal);
    } finally {
      start = performance.now();
      lifecycle[action]();
      if (action === "terminate") await manager.dispose();
      else await manager.waitForChecks();
    }
    assert.ok(await check);
    assert.ok(performance.now() - start < 1500);
    if (process.platform === "linux") {
      // Delivery to both group members is synchronous, their exits are not.
      // A subreaper may keep the grandchild as a zombie briefly.
      for (;;) {
        try {
          if (/\) [ZX] /.test(fs.readFileSync(`/proc/${pid}/stat`, "utf8"))) break;
        } catch (error) {
          if ((error as NodeJS.ErrnoException).code === "ENOENT") break;
          throw error;
        }
        assert.ok(performance.now() - start < 1500, "wrapper child is still executing");
        await delay(10);
      }
    }
    assert.equal(f.children.length, 0);
  });
}

test("localhost retries a transport failure and stops on an HTTP reply", async t => {
  const f = fixture();
  f.publish({ host: "localhost" });
  t.mock.method(require("node:dns/promises") as typeof dns, "lookup", async () => [
    { address: "::1", family: 6 }, { address: "127.0.0.1", family: 4 },
  ]);
  f.control.response = async url => {
    if (url.includes("[::1]")) throw Object.assign(new Error(), { code: "ENETUNREACH" });
    return Response.json(f.healthy());
  };
  const manager = f.manager();
  assert.equal((await manager.connectOrStart()).baseUrl, "http://127.0.0.1:43210");
  assert.equal(f.urls.length, 2);
  f.control.response = async () => new Response("", { status: 503 });
  await assert.rejects(manager.connectOrStart(), /did not answer/);
  assert.equal(f.urls.length, 3);
});

test("a numeric port spelled as a JSON float reaches the real entry without a health request", async t => {
  const f = fixture();
  const { record } = await servingStandIn(f, t);
  const raw = JSON.stringify({ ...record, nested: { port: 43210 } }).replace('"port":43210', '"po\\u0072t":43210e0');
  fs.writeFileSync(f.recordPath, raw);
  f.control.response = async () => Response.json(f.healthy());
  await assert.rejects(f.manager(true).connectOrStart(), /no usable port/);
  assert.deepEqual(f.urls, []);
});

test("refusal gives the configured module invocation and displays the recorded host", async () => {
  const f = fixture();
  const exe = path.join(f.root, "python's interpreter");
  await assert.rejects(f.manager(false, exe).connectOrStart(), error => {
    const quote = (arg: string) => "'" + arg.replace(/'/g, process.platform === "win32" ? "''" : "'\\''") + "'";
    assert.ok(String(error).includes(`${quote(exe)} -P -m openphysics.cli daemon stop --project-root ${quote(f.root)}`));
    return true;
  });
  f.publish({host: "remote.example"});
  f.control.check = async () => ({ ...f.record, host: "remote.example", decision: "off_loopback" });
  await assert.rejects(f.manager().connectOrStart(), /names host remote\.example\./);
});

const stopCommand = extension.slice(extension.indexOf("async function stopDaemon()"),
  extension.indexOf("async function startFreshDaemon("));
const allCommands = ts.transpile(commandSource + stopCommand + "\n({ startDaemon, restartDaemon, stopDaemon })");
function stopContext(manager: DaemonManager, daemonClient: DaemonClientLifecycle<EventStreamClient>) {
  return {
    manager, daemonClient, state: undefined, treeProvider: undefined, output: undefined, ENGINE_STOP_CONFIRM_MS: 130000,
    engineStoppedByUser: false, engineStopping: false, daemonDownNotified: false, renderStatus() {},
    skillDiagnosticsCoordinator: undefined, hostStateCoordinator: undefined, formatError,
  };
}

function stopEngine(manager: DaemonManager, daemonClient: DaemonClientLifecycle<EventStreamClient>) {
  return runInNewContext(ts.transpile(stopCommand + "\nstopDaemon()"), stopContext(manager, daemonClient));
}

function gate() {
  let open!: () => void;
  const ready = new Promise<void>(resolve => { open = resolve; });
  return { ready, open };
}

async function connectedCommands(ambient?: () => Promise<void>) {
  const f = fixture();
  const manager = f.manager();
  const daemonClient = new DaemonClientLifecycle<BackendClient>();
  const posts: (string | null)[] = [];
  let unhealthy = false;
  let onPost = () => {};
  f.control.response = async (_url, _signal, init) => {
    if (init?.method === "POST") {
      posts.push(new Headers(init.headers).get("authorization"));
      onPost();
      return Response.json({ ok: true });
    }
    return unhealthy ? new Response("", { status: 503 }) : Response.json(f.healthy());
  };
  daemonClient.replaceClient(manager.createClient(await manager.connectOrStart()));
  const runner = new LifecycleTaskRunner<boolean>(async connection => {
    if (connection) daemonClient.replaceClient(manager.createClient(connection));
    else await ambient?.();
  });
  const context = {
    ...stopContext(manager, daemonClient),
    state: new ExtensionState(),
    ENGINE_RESTARTED_MESSAGE: "restarted",
    treeProvider: { refresh() {} },
    lifecycleRunner: runner,
    output: { appendLine: (line: string) => f.logs.push(line) },
    vscode: { window: { showInformationMessage() {}, showErrorMessage() {} } },
  };
  const actions = runInNewContext(allCommands, context) as Record<"startDaemon" | "restartDaemon" | "stopDaemon", () => Promise<void>>;
  return { f, manager, daemonClient, posts, runner, context, actions,
    degrade: (value: boolean) => { unhealthy = value; }, onPost: (fn: () => void) => { onPost = fn; } };
}

for (const middle of ["startDaemon", "restartDaemon"] as const) {
  test(`the final Stop supersedes a queued ${middle}`, async t => {
    const entered = gate();
    const refresh = gate();
    const h = await connectedCommands(() => { entered.open(); return refresh.ready; });
    t.mock.method(h.manager, "waitForStopped", async () => true);
    const ambient = h.runner.requestRefresh();
    await entered.ready;
    const check = gate();
    t.mock.method(h.manager, "waitForChecks", () => check.ready);
    const first = h.actions.stopDaemon();
    const start = h.actions[middle]();
    const last = h.actions.stopDaemon();
    check.open();
    await first;
    refresh.open();
    await Promise.all([ambient, start, last]);
    assert.deepEqual(h.posts, ["Bearer test-credential"]);
    assert.equal(h.context.engineStoppedByUser, true);
    assert.equal(h.daemonClient.client, undefined);
  });

  test(`the final Stop keeps the incumbent while ${middle} is checking`, async t => {
    const h = await connectedCommands();
    t.mock.method(h.manager, "waitForStopped", async () => true);
    const previous = gate();
    const wait = t.mock.method(h.manager, "waitForChecks", () => previous.ready);
    const first = h.actions.stopDaemon();
    const entered = gate();
    const checking = gate();
    h.degrade(true);
    h.f.control.check = async ({ signal }) => {
      entered.open();
      await checking.ready;
      signal.throwIfAborted();
      return { ...h.f.record, decision: "start" };
    };
    const start = h.actions[middle]();
    await entered.ready;
    const last = h.actions.stopDaemon();
    checking.open();
    previous.open();
    await Promise.all([first, start, last]);
    assert.ok(wait.mock.callCount() >= 2);
    assert.deepEqual(h.posts, ["Bearer test-credential"]);
    assert.deepEqual(h.f.children, []);
    assert.equal(h.daemonClient.client, undefined);
  });

  test(`the latest ${middle} runs after Stop cancels a prior Start`, async t => {
    const h = await connectedCommands();
    t.mock.method(h.manager, "waitForStopped", async () => true);
    const entered = gate();
    const checking = gate();
    h.degrade(true);
    h.f.control.check = async ({ signal }) => {
      entered.open();
      await checking.ready;
      signal.throwIfAborted();
      return { ...h.f.record, decision: "start" };
    };
    const first = h.actions.startDaemon();
    await entered.ready;
    const stop = h.actions.stopDaemon();
    h.degrade(false);
    const last = h.actions[middle]();
    checking.open();
    await Promise.all([first, stop, last]);
    assert.deepEqual(h.posts, []);
    assert.equal(h.context.engineStoppedByUser, false);
    assert.equal(h.daemonClient.client?.url, middle === "startDaemon"
      ? "http://127.0.0.1:43210" : "http://127.0.0.1:43211");
  });
}

for (const projectRoot of [undefined, 72]) {
  test(`Stop waits for the recorded generation with project_root=${projectRoot}`, async t => {
    const h = await connectedCommands();
    h.f.publish({ project_root: projectRoot });
    // Attach through the unusual record, then keep it standing through the POST.
    h.daemonClient.replaceClient(h.manager.createClient(await h.manager.connectOrStart()));
    const polls: (() => void)[] = [];
    t.mock.method(h.manager as unknown as { scheduleTimer(fn: () => void): void }, "scheduleTimer",
      (fn: () => void) => { polls.push(fn); });
    const stop = h.actions.stopDaemon();
    await delay(0);
    assert.deepEqual(h.posts, ["Bearer test-credential"]);
    assert.equal(h.context.engineStopping, true);
    assert.equal(polls.length, 1);
    fs.unlinkSync(h.f.recordPath);
    polls[0]();
    await stop;
    assert.equal(h.context.engineStopping, false);
  });
}

test("Stop confirms the old generation when a replacement publishes during the POST", async t => {
  const h = await connectedCommands();
  h.onPost(() => h.f.publish({ pid: h.f.record.pid + 1, started_at: "2026-04-03T14:30:01Z" }));
  const poll = t.mock.method(h.manager as unknown as { scheduleTimer(fn: () => void): void }, "scheduleTimer",
    () => { fs.unlinkSync(h.f.recordPath); });
  const stop = h.actions.stopDaemon();
  await delay(0);
  assert.deepEqual(h.posts, ["Bearer test-credential"]);
  assert.equal(poll.mock.callCount(), 0);
  await stop;
});

test("the checker explains the Python requirement when the interpreter rejects -P", { skip: standInUnavailable }, async () => {
  const f = fixture();
  const exe = interpreter(f.root, 'print("Unknown option: -P", file=sys.stderr)\nraise SystemExit(2)');
  await assert.rejects(f.manager(true, exe).connectOrStart(), /rejected -P.*requires Python 3\.12.*pythonPath/);
  assert.equal(f.children.length, 0);
});

test("the checker reports rejection of -P even when its stdin closes first", async t => {
  const f = fixture();
  const child = Object.assign(new EventEmitter(), {
    stdin: new PassThrough(), stdout: new PassThrough(), stderr: new PassThrough(),
  });
  t.mock.method(childProcess, "spawn", () => {
    queueMicrotask(() => {
      child.stdin.emit("error", Object.assign(new Error("write EPIPE"), { code: "EPIPE" }));
      child.stderr.write("Unknown option: -P\n");
      child.emit("close", 2, null);
    });
    return child;
  });
  await assert.rejects(f.manager(true).connectOrStart(), /rejected -P.*requires Python 3\.12.*pythonPath/);
  assert.equal(f.children.length, 0);
});

for (const missing of [false, true]) {
  test(`discovery checks the fingerprint with a ${missing ? "missing" : "stale"} recorded root`, async () => {
    const f = fixture();
    f.publish({ project_root: missing ? undefined : f.root + "-old" });
    f.control.response = async () => Response.json(f.healthy());
    const manager = f.manager();
    assert.equal((await manager.connectOrStart()).source, "lock");
    assert.equal((await manager.refreshConnection()).token, f.record.token);
    assert.deepEqual(f.urls.map(url => new URL(url).pathname), ["/health", "/health"]);
    assert.deepEqual(f.args, []);
    assert.deepEqual(f.children, []);
  });
}

test("a Start that attaches while Stop waits for checks keeps its engine", async t => {
  const f = fixture();
  const manager = f.manager();
  const daemonClient = new DaemonClientLifecycle<BackendClient>();
  const methods: string[] = [];
  f.control.response = async (_url, _signal, init) => {
    methods.push(init?.method ?? "GET");
    return Response.json(init?.method === "POST" ? { ok: true } : f.healthy());
  };
  daemonClient.replaceClient(manager.createClient(await manager.connectOrStart()));
  let release!: () => void;
  const checks = new Promise<void>(resolve => { release = resolve; });
  t.mock.method(manager, "waitForChecks", () => checks);
  const confirmation = t.mock.method(manager, "waitForStopped", async () => true);
  const context = {
    ...stopContext(manager, daemonClient),
    state: new ExtensionState(),
    treeProvider: { refresh() {} },
    lifecycleRunner: new LifecycleTaskRunner(async connection => {
      if (connection) daemonClient.replaceClient(manager.createClient(connection));
    }),
    vscode: { window: { showInformationMessage() {} } },
  };
  const stop = runInNewContext(ts.transpile(stopCommand + "\nstopDaemon()"), context);
  await runInNewContext(commands + "\nstartDaemon()", context);
  const attached = daemonClient.client;
  assert.ok(attached);
  release();
  await stop;
  assert.equal(daemonClient.client, attached);
  assert.deepEqual(methods, ["GET", "GET"]);
  assert.equal(confirmation.mock.callCount(), 0);
});

test("Stop omits the held connection as soon as Restart observes a foreign answer", async t => {
  const f = fixture();
  const manager = f.manager();
  const daemonClient = new DaemonClientLifecycle();
  f.control.response = async () => Response.json(f.healthy());
  daemonClient.replaceClient(manager.createClient(await manager.connectOrStart()));
  f.control.response = async () => Response.json({ ...f.healthy(), project_fingerprint: "foreign" });
  let entered!: () => void;
  const checking = new Promise<void>(resolve => { entered = resolve; });
  f.control.check = async ({ signal }) => {
    entered();
    return new Promise((_res, reject) => signal.addEventListener("abort", () => reject(signal.reason)));
  };
  const confirmation = t.mock.method(manager, "waitForStopped", async () => true);
  const restarting = manager.startDaemon(daemonClient.startupScope()).then(() => false, () => true);
  await checking;
  await stopEngine(manager, daemonClient);
  assert.ok(await restarting);
  assert.deepEqual(f.urls.map(url => new URL(url).pathname), ["/health", "/health"]);
  assert.equal(confirmation.mock.callCount(), 0);
});

for (const ownsChild of [true, false]) {
  test(`guard: Stop with an empty client holder and ownsPreInit=${ownsChild}`, async t => {
    const f = fixture();
    const manager = f.manager();
    const daemonClient = new DaemonClientLifecycle();
    if (ownsChild) {
      fs.unlinkSync(f.recordPath);
      f.control.initialized = false;
      const connection = await manager.connectOrStart(daemonClient.startupScope());
      const client = manager.createClient(connection);
      daemonClient.replaceClient(client);
      const failed = await daemonClient.probeCurrentClient(client, () => client.health());
      assert.equal(failed.invalidated, true);
      assert.equal(daemonClient.client, undefined);
      await assert.rejects(manager.connectOrStart(), /Use OpenPhysics: Stop Engine/);
    }
    const confirmation = t.mock.method(manager, "waitForStopped", async () => true);
    f.urls.length = 0;
    const authorizations: (string | null)[] = [];
    f.control.response = async (_url, _signal, init) => {
      authorizations.push(new Headers(init?.headers).get("authorization"));
      return Response.json({ ok: true });
    };
    await stopEngine(manager, daemonClient);
    assert.deepEqual(f.urls.map(url => new URL(url).pathname), ownsChild ? ["/admin/shutdown"] : []);
    assert.deepEqual(authorizations, ownsChild ? ["Bearer child-token"] : []);
    assert.equal(confirmation.mock.callCount(), Number(ownsChild));
  });
}

test("guard: the wizard-published record takes over the pre-init child's connection", async () => {
  const f = fixture();
  const manager = f.manager();
  fs.unlinkSync(f.recordPath);
  f.control.initialized = false;
  await manager.connectOrStart();
  f.publish({ port: 43211 });
  f.control.response = async () => Response.json(f.healthy());
  assert.equal((await manager.connectOrStart()).source, "lock");
  assert.equal(f.children.length, 1);
});

test("an interrupted check retains the observed record for the next start decision", async () => {
  const f = fixture();
  const manager = f.manager();
  f.control.response = async () => {
    fs.unlinkSync(f.recordPath);
    return new Response("", { status: 503 });
  };
  f.control.check = async () => { throw new Error("interpreter unavailable"); };
  await assert.rejects(manager.connectOrStart(), /interpreter unavailable/);
  f.control.check = async () => ({ ...f.record, decision: "stopping_changed" });
  await assert.rejects(manager.connectOrStart(), /still running after its record changed/);
  assert.equal(f.children.length, 0);
});
