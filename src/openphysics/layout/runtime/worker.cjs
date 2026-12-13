'use strict';
// Only this thread enters synchronous Wasm. The broker's event loop remains
// responsive and its OS gate remains held until this entire process exits.
const fs = require('node:fs');
const {parentPort, workerData} = require('node:worker_threads');
const {performance} = require('node:perf_hooks');
let current = null;
function capture(fd, data) {
  if (!current) return;
  const state = current[fd];
  const buffer = Buffer.from(data);
  const part = buffer.subarray(0, Math.max(0, current.limit - state.bytes));
  if (part.length) state.parts.push(part);
  state.bytes += buffer.length;
}
const originalWrite = fs.writeSync;
fs.writeSync = function(fd, data, offset, length, position) {
  if (current && (fd === 1 || fd === 2)) {
    const buffer = typeof data === 'string' ? Buffer.from(data) : Buffer.from(data.buffer, data.byteOffset, data.byteLength);
    const begin = typeof data === 'string' ? 0 : (offset || 0);
    const count = typeof data === 'string' ? buffer.length : (length === undefined ? buffer.length - begin : length);
    capture(fd, buffer.subarray(begin, begin + count));
    return count;
  }
  return originalWrite.apply(this, arguments);
};
const create = require(workerData.module);
const ready = create({locateFile: name => name.endsWith('.wasm') ? workerData.binary : name,
  print: line => capture(1, String(line) + '\n'), printErr: line => capture(2, String(line) + '\n')});
parentPort.on('message', async message => {
  const begin = performance.now();
  current = {limit: message.limit, 1: {bytes: 0, parts: []}, 2: {bytes: 0, parts: []}};
  let returncode = null, error = null;
  try { const module = await ready; returncode = module.callMain(message.args); }
  catch (failure) { error = String(failure).slice(0, 4096); }
  const output = {returncode, error, elapsed_ms: performance.now() - begin,
    stdout: Buffer.concat(current[1].parts).toString('base64'),
    stderr: Buffer.concat(current[2].parts).toString('base64'),
    stdout_bytes: current[1].bytes, stderr_bytes: current[2].bytes,
    stdout_truncated: current[1].bytes > current.limit, stderr_truncated: current[2].bytes > current.limit};
  current = null;
  parentPort.postMessage(output);
});
