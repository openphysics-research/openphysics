/**
 * The fixture's scratch directories must not outlive the process that made
 * them: an extension-test run that leaves them behind fills the system temp
 * dir until nothing on the machine can write.
 *
 * The check runs the fixture in a child process — the run root is removed on
 * exit, so only a process that has already exited proves the point — and
 * compares the temp dir before and after.
 */
import { execFileSync } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import test from "node:test";
import assert from "node:assert/strict";
import { currentRunRoot, tmpDir } from "./backendFixture";

test("a run leaves no scratch directories in the temp dir", () => {
  const before = new Set(fs.readdirSync(os.tmpdir()));

  const fixture = path.join(__dirname, "backendFixture.js");
  const script = `
    const fixture = require(${JSON.stringify(fixture)});
    const dirs = [fixture.tmpDir(), fixture.tmpDir("op-ext-probe-")];
    for (const dir of dirs) {
      if (!require("node:fs").existsSync(dir)) {
        throw new Error("fixture did not create " + dir);
      }
    }
    process.stdout.write(JSON.stringify({ pid: process.pid, dirs }));
  `;
  const run = JSON.parse(
    execFileSync(process.execPath, ["-e", script], { encoding: "utf8" })
  ) as { pid: number; dirs: string[] };

  for (const dir of run.dirs) {
    assert.equal(fs.existsSync(dir), false, `${dir} outlived the run that made it`);
  }

  // Scoped to the child's own entries: sibling test processes write their own
  // scratch roots into the same temp dir while this test runs.
  const leaked = fs
    .readdirSync(os.tmpdir())
    .filter((entry) => !before.has(entry) && entry.includes(`-${run.pid}-`));
  assert.deepEqual(leaked, [], `the run left entries in ${os.tmpdir()}`);
});

test("scratch directories live inside this process's run root", () => {
  const dir = tmpDir();
  assert.equal(path.dirname(dir), currentRunRoot());
  assert.equal(path.dirname(currentRunRoot()), os.tmpdir());
});
