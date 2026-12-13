'use strict';
// fd 0 is the inherited OS execution gate. Never read, replace or close it.
// Native children inherit that file object; Wasm workers die with this process.
const fs = require('node:fs');
const path = require('node:path');
const net = require('node:net');
const crypto = require('node:crypto');
const {spawn} = require('node:child_process');
const {Worker} = require('node:worker_threads');
const {performance} = require('node:perf_hooks');

const directory = path.resolve(process.argv[2]);
const token = process.argv[3];
let bootstrap = process.argv[4];
const MAX_MESSAGE = 256 * 1024;
let owner = null, lease = null, running = null, warm = null;
let idleSince = performance.now(), idleTimer = null;
let stopping = false;
let idleMinutes = JSON.parse(fs.readFileSync(path.join(directory, 'runtime.json'))).idle_timeout_minutes;

function syncDirectory(folder) {
  if (process.platform === 'win32') return;
  const fd = fs.openSync(folder, 'r');
  try { fs.fsyncSync(fd); } finally { fs.closeSync(fd); }
}
function publish(file, value, immutable = false) {
  const temporary = file + '.tmp.' + crypto.randomBytes(8).toString('hex');
  let fd;
  try {
    fd = fs.openSync(temporary, 'wx', 0o600);
    fs.writeFileSync(fd, JSON.stringify(value));
    fs.fsyncSync(fd); fs.closeSync(fd); fd = undefined;
    if (immutable) fs.linkSync(temporary, file);
    else fs.renameSync(temporary, file);
    syncDirectory(path.dirname(file));
  } finally {
    if (fd !== undefined) fs.closeSync(fd);
    try { fs.unlinkSync(temporary); } catch (error) { if (error.code !== 'ENOENT') throw error; }
  }
}
function timer() {
  clearTimeout(idleTimer);
  if (stopping) return;
  if (running || owner) return;
  const remaining = idleMinutes * 60000 - (performance.now() - idleSince);
  if (remaining > 0) {
    idleTimer = setTimeout(timer, Math.min(remaining, 2147483647));
    return;
  }
  shutdown();
}
function shutdown() {
  if (stopping) return;
  stopping = true; // Already accepted sockets must not acquire during teardown.
  server.close();
  const end = warm ? warm.worker.terminate() : Promise.resolve();
  end.finally(() => process.exit(0));
}
function idle() { idleSince = performance.now(); timer(); }
function reply(socket, value) {
  if (!socket.destroyed) socket.write(JSON.stringify({ok: true, ...value}) + '\n');
}
function errorRecord(error) {
  return {code: error.code || null, errno: Number.isInteger(error.errno) ? error.errno : null,
    winerror: Number.isInteger(error.winerror) ? error.winerror : null, syscall: error.syscall || null};
}
function native(argv, options = {}) {
  return new Promise(resolve => {
    let child, deadline, settled = false, didSpawn = false, spawnError = null, failure = null;
    let timedOut = false, stdoutBytes = 0, stderrBytes = 0;
    const stdout = [], stderr = [];
    const limit = options.limit === undefined ? 65536 : options.limit;
    const begin = performance.now();
    const capture = (chunks, output, block, prior) => {
      const part = block.subarray(0, Math.max(0, limit - prior));
      if (part.length) {
        if (output === undefined) chunks.push(part);
        else try { fs.writeSync(output, part); } catch (error) { failure ||= String(error).slice(0, 4096); }
      }
      return prior + block.length;
    };
    const finish = (code, signal) => {
      if (settled) return;
      settled = true; clearTimeout(deadline);
      resolve({returncode: code, signal, error: failure, spawn_error: spawnError,
        timed_out: timedOut, native_pid: child ? child.pid || null : null,
        elapsed_ms: performance.now() - begin, stdout_bytes: stdoutBytes, stderr_bytes: stderrBytes,
        stdout_truncated: stdoutBytes > limit, stderr_truncated: stderrBytes > limit,
        stdout: Buffer.concat(stdout).toString(), stderr: Buffer.concat(stderr).toString()});
    };
    try {
      child = spawn(argv[0], argv.slice(1), {stdio: ['inherit', 'pipe', 'pipe'],
        cwd: options.cwd || undefined, env: options.env || process.env, windowsHide: true});
      child.once('spawn', () => { didSpawn = true; if (options.started) options.started(child.pid); });
      child.stdout.on('data', block => { stdoutBytes = capture(stdout, options.stdout, block, stdoutBytes); });
      child.stderr.on('data', block => { stderrBytes = capture(stderr, options.stderr, block, stderrBytes); });
      child.once('error', error => {
        if (!didSpawn) spawnError = errorRecord(error);
        failure = String(error).slice(0, 4096);
      });
      // 'close' follows actual child exit and drain of both bounded log pipes.
      child.once('close', finish);
      if (options.timeout) deadline = setTimeout(() => {
        timedOut = true; failure = 'native startup probe timed out'; child.kill('SIGKILL');
        // The timeout requests termination. Completion waits for actual exit.
      }, options.timeout);
    } catch (error) {
      spawnError = errorRecord(error); failure = String(error).slice(0, 4096); finish(null, null);
    }
  });
}
async function wasm(spec, args, limit) {
  if (!spec || typeof spec.identity !== 'string' || !path.isAbsolute(spec.module) || !path.isAbsolute(spec.binary))
    throw new Error('invalid pinned Wasm assets');
  if (warm && warm.identity !== spec.identity) { await warm.worker.terminate(); warm = null; }
  if (!warm) {
    const worker = new Worker(path.join(__dirname, 'worker.cjs'), {workerData: spec});
    warm = {worker, identity: spec.identity};
    // Error/exit events are also observed during each request below.
    worker.on('error', () => {});
    worker.on('exit', () => { if (warm && warm.worker === worker) warm = null; });
  }
  const worker = warm.worker;
  return new Promise((resolve, reject) => {
    const clear = () => { worker.off('message', message); worker.off('error', failure); worker.off('exit', exited); };
    let workerError = null;
    const failure = error => { workerError = error; }; // Error is followed by actual worker exit.
    const exited = code => { clear(); reject(workerError || new Error(`Wasm worker exited during solve (${code})`)); };
    const message = result => {
      clear();
      if (result.error) {
        // A trap can leave Emscripten's ABORT latch set. The completed call
        // releases no reservation until actual thread termination finishes.
        worker.terminate().then(() => resolve(result), reject);
      } else resolve(result);
    };
    worker.once('message', message); worker.once('error', failure); worker.once('exit', exited);
    worker.postMessage({args, limit});
  });
}
async function runJob(message, context) {
  const begin = performance.now();
  const folder = path.resolve(message.directory);
  const id = message.generation;
  if (typeof id !== 'string' || !/^[1-9][0-9]{0,19}$/.test(id) || BigInt(id) > 18446744073709551615n || folder !== message.directory)
    throw new Error('invalid job directory or generation');
  const generation = BigInt(id) <= BigInt(Number.MAX_SAFE_INTEGER) ? Number(id) : id;
  if (!Number.isSafeInteger(message.max_log_bytes) || message.max_log_bytes < 0 || message.max_log_bytes > 16777216)
    throw new Error('invalid log limit');
  const file = kind => path.join(folder, `${kind}-${generation}${kind === 'stdout' || kind === 'stderr' ? '.log' : '.json'}`);
  const identity = {version: 1, generation, worker_pid: process.pid, worker_create_time: null,
    native_pid: null, native_create_time: null, backend: message.backend};
  let stdout, stderr, result;
  try {
    stdout = fs.openSync(file('stdout'), 'wx', 0o600);
    stderr = fs.openSync(file('stderr'), 'wx', 0o600);
    const started = pid => {
      identity.native_pid = pid;
      try { publish(file('started'), identity, true); } catch (_) { /* completion/output still permit recovery */ }
    };
    if (message.backend === 'native') {
      result = await native(message.argv, {stdout, stderr, limit: message.max_log_bytes,
        cwd: message.cwd, env: message.env, started});
      if (result.spawn_error && message.wasm) {
        // An unspawned child is an availability failure. The close event above
        // establishes this attempt ended before entering the fallback.
        identity.backend = 'wasm';
        publish(message.selection_path, {...message.selection, backend: 'wasm',
          last_probe: Date.now() / 1000, reason: result.error || 'native launch unavailable',
          probe: {returncode: result.returncode, spawn_error: result.spawn_error, timed_out: false}});
      }
    }
    if (identity.backend === 'wasm') {
      started(null);
      const verb = message.argv.indexOf('run');
      if (verb < 0) throw new Error('Wasm job has no run command');
      result = await wasm(message.wasm, message.argv.slice(verb), message.max_log_bytes);
      fs.writeSync(stdout, Buffer.from(result.stdout || '', 'base64'));
      fs.writeSync(stderr, Buffer.from(result.stderr || '', 'base64'));
    } else if (identity.backend !== 'native') throw new Error('unknown layout backend');
  } catch (error) {
    result = {returncode: null, error: String(error).slice(0, 4096), elapsed_ms: performance.now() - begin};
  } finally {
    for (const fd of [stdout, stderr]) if (fd !== undefined) {
      try { fs.fsyncSync(fd); } catch (error) { result.error ||= String(error).slice(0, 4096); }
      fs.closeSync(fd);
    }
  }
  delete result.stdout; delete result.stderr;
  const completion = {...identity, ...result, supervisor_elapsed_ms: performance.now() - begin};
  try { publish(file('completion'), completion, true); } catch (_) { /* gate still permits output recovery */ }
  context.result = completion.returncode === 0 && !completion.error ? 0 : 1;
}

const server = net.createServer(socket => {
  socket.setNoDelay(true);
  socket.setTimeout(5000, () => socket.destroy());
  const context = {buffer: Buffer.alloc(0), pending: Promise.resolve(), result: null, lease: null};
  socket.on('error', () => socket.destroy());
  socket.on('close', () => {
    if (owner === socket) { owner = null; if (!running) { lease = null; idle(); } }
  });
  async function dispatch(message) {
    if (message.token !== token) throw new Error('unauthorized layout broker request');
    socket.setTimeout(0);
    if (message.command === 'shutdown') {
      if (running || owner) reply(socket, {busy: true});
      else { reply(socket, {stopping: true}); shutdown(); }
      return;
    }
    if (message.command === 'configure') {
      if (!Number.isSafeInteger(message.idle_timeout_minutes) || message.idle_timeout_minutes < 1)
        throw new Error('idle timeout must be a positive integer');
      idleMinutes = message.idle_timeout_minutes; timer(); reply(socket, {}); return;
    }
    if (message.command === 'reserve') {
      if (fs.existsSync(path.join(directory, 'disabled'))) { reply(socket, {reserved: false}); return; }
      if (stopping) { reply(socket, {reserved: false}); return; }
      if (bootstrap && message.bootstrap !== bootstrap) { reply(socket, {reserved: false}); return; }
      if (running || owner) { reply(socket, {reserved: false}); return; }
      owner = socket; lease = crypto.randomBytes(16).toString('hex'); context.lease = lease;
      bootstrap = null;
      clearTimeout(idleTimer); reply(socket, {reserved: true, lease}); return;
    }
    if (message.command === 'status') {
      if (message.lease !== context.lease) throw new Error('invalid reservation');
      reply(socket, {running: Boolean(running && running.lease === message.lease), returncode: context.result}); return;
    }
    if (owner !== socket || lease !== message.lease || running) throw new Error('layout reservation is not available');
    if (fs.existsSync(path.join(directory, 'disabled'))) throw new Error('Graph layout is disabled while the backend is removed.');
    if (!Array.isArray(message.argv) || !message.argv.length || message.argv.some(arg => typeof arg !== 'string' || arg.includes('\0')))
      throw new Error('invalid layout command');
    if (message.command === 'probe') {
      running = {lease};
      try { reply(socket, await native(message.argv, {timeout: 10000, limit: 16384})); }
      finally { running = null; if (!owner) { lease = null; idle(); } }
      return;
    }
    if (message.command !== 'run') throw new Error('unknown layout broker command');
    running = {lease};
    reply(socket, {started: true});
    runJob(message, context).catch(() => { context.result = 1; }).finally(() => {
      running = null; owner = null; lease = null; idle();
    });
  }
  socket.on('data', chunk => {
    context.buffer = Buffer.concat([context.buffer, chunk]);
    if (context.buffer.length > MAX_MESSAGE) { socket.destroy(); return; }
    let end;
    while ((end = context.buffer.indexOf(10)) !== -1) {
      const line = context.buffer.subarray(0, end); context.buffer = context.buffer.subarray(end + 1);
      context.pending = context.pending.then(() => dispatch(JSON.parse(line))).catch(error => {
        if (!socket.destroyed) socket.end(JSON.stringify({ok: false, error: String(error).slice(0, 4096)}) + '\n');
      });
    }
  });
});
server.listen(0, '127.0.0.1', () => {
  publish(path.join(directory, 'broker.json'), {version: 1, port: server.address().port, token, pid: process.pid});
  idle();
});
setTimeout(() => { if (bootstrap) process.exit(0); }, 10000).unref();
