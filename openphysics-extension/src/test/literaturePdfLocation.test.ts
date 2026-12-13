import { strict as assert } from "node:assert";
import { mkdtemp, mkdir, realpath, rm, symlink, unlink, utimes, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import * as path from "node:path";
import { test, TestContext } from "node:test";

import { literaturePdfPage } from "../literaturePdfLocation";

type Runner = NonNullable<Parameters<typeof literaturePdfPage>[2]>;
const pageOutput = (page: string) => `This is SyncTeX\nSyncTeX result begin\nPage:${page}\nx:10\nSyncTeX result end\n`;

async function linkOrSkip(t: TestContext, target: string, link: string, type: "file" | "dir" = "file"): Promise<boolean> {
  try {
    await symlink(target, link, type);
    return true;
  } catch (error) {
    if (!["EPERM", "EACCES", "ENOTSUP"].includes((error as NodeJS.ErrnoException).code ?? "")) throw error;
    t.skip("This host does not permit creating symlinks.");
    return false;
  }
}

async function fixture(t: TestContext, suffix = ".synctex") {
  const root = await realpath(await mkdtemp(path.join(tmpdir(), "openphysics-synctex-")));
  t.after(async () => rm(root, { recursive: true, force: true }));
  const sourceRoot = path.join(root, "source");
  await mkdir(sourceRoot);
  const source = path.join(sourceRoot, "main.tex");
  const pdf = path.join(root, "paper.pdf");
  const sidecar = path.join(root, `paper${suffix}`);
  await Promise.all([writeFile(pdf, "PDF"), writeFile(source, "Source"), writeFile(sidecar, "SyncTeX")]);
  return { root, sourceRoot, source, pdf, sidecar };
}

test("an existing plain or compressed sidecar provides a positive page with a bounded direct command", async (t) => {
  for (const suffix of [".synctex", ".synctex.gz"]) {
    const f = await fixture(t, suffix);
    const captured: Parameters<Runner>[] = [];
    const run: Runner = async (...args) => { captured.push(args); return pageOutput("3"); };
    assert.equal(await literaturePdfPage(f.pdf, { file: "source/main.tex", line: 18 }, run), 3);
    assert.equal(captured.length, 1);
    const [command, args, options] = captured[0];
    assert.equal(command, "synctex");
    assert.deepEqual(args, ["view", "-i", `18:0:${f.source}`, "-o", f.pdf]);
    assert.equal(options.cwd, f.sourceRoot);
    assert.equal(options.shell, false);
    assert.ok(Number(options.timeout) > 0 && Number(options.timeout) <= 2000);
    assert.ok(Number(options.maxBuffer) <= 256 * 1024);
  }
});

test("viewer/editor and alternate build-directory environment settings never reach SyncTeX", async (t) => {
  const f = await fixture(t);
  const keys = ["SYNCTEX_VIEWER", "SYNCTEX_EDITOR", "SYNCTEX_BUILD_DIRECTORY", "synctex_viewer"];
  const before = keys.map((key) => process.env[key]);
  t.after(() => keys.forEach((key, index) => {
    if (before[index] === undefined) delete process.env[key];
    else process.env[key] = before[index];
  }));
  keys.forEach((key) => { process.env[key] = "must not execute or search"; });
  await literaturePdfPage(f.pdf, { file: "main.tex", line: 1 }, async (_command, _args, options) => {
    for (const key of keys) assert.equal(options.env?.[key], undefined);
    assert.ok(Object.keys(options.env ?? {}).some((name) => /^path$/i.test(name)), "the installed tool can still be found on PATH");
    return pageOutput("1");
  });
});

test("missing locations, files, or adjacent same-basename metadata skip the subprocess", async (t) => {
  const f = await fixture(t);
  let calls = 0;
  const run: Runner = async () => { calls += 1; return pageOutput("2"); };
  for (const reference of [{}, { file: "main.tex" }, { line: 1 }, { file: "missing.tex", line: 1 }, { file: "main.tex", line: 0 }]) {
    assert.equal(await literaturePdfPage(f.pdf, reference, run), undefined);
  }
  await unlink(f.sidecar);
  await writeFile(path.join(f.root, "main.synctex"), "unrelated sidecar");
  await writeFile(path.join(f.sourceRoot, "paper.synctex"), "wrong output directory");
  assert.equal(await literaturePdfPage(f.pdf, { file: "main.tex", line: 1 }, run), undefined);
  assert.equal(calls, 0);
});

test("absolute paths, traversal, and source symlinks escaping the paper never reach SyncTeX", async (t) => {
  const f = await fixture(t);
  const outside = path.join(f.root, "outside.tex");
  await writeFile(outside, "outside source root");
  if (!await linkOrSkip(t, outside, path.join(f.sourceRoot, "escape.tex"))) return;
  let calls = 0;
  const run: Runner = async () => { calls += 1; return pageOutput("2"); };
  for (const file of [outside, "../outside.tex", "source/../outside.tex", "sub/../../outside.tex", "C:\\outside.tex", "\\\\server\\share\\outside.tex", "escape.tex", "main.tex\u0000"]) {
    assert.equal(await literaturePdfPage(f.pdf, { file, line: 1 }, run), undefined, file);
  }
  assert.equal(calls, 0);
});

test("a source root or either sidecar symlink cannot redirect lookup to another tree", async (t) => {
  const f = await fixture(t);
  await unlink(f.sidecar);
  if (!await linkOrSkip(t, f.source, f.sidecar)) return;
  await writeFile(path.join(f.root, "paper.synctex.gz"), "another real sidecar");
  let calls = 0;
  const run: Runner = async () => { calls += 1; return pageOutput("2"); };
  assert.equal(await literaturePdfPage(f.pdf, { file: "main.tex", line: 1 }, run), undefined);
  await unlink(f.sidecar);
  await writeFile(f.sidecar, "real sidecar");
  await rm(f.sourceRoot, { recursive: true });
  const otherSource = path.join(f.root, "other-source");
  await mkdir(otherSource);
  await writeFile(path.join(otherSource, "main.tex"), "source");
  if (!await linkOrSkip(t, otherSource, f.sourceRoot, "dir")) return;
  assert.equal(await literaturePdfPage(f.pdf, { file: "main.tex", line: 1 }, run), undefined);
  assert.equal(calls, 0);
});

test("duplicate sidecar forms leave the metadata untouched and open without a page lookup", async (t) => {
  const f = await fixture(t);
  await writeFile(path.join(f.root, "paper.synctex.gz"), "second sidecar");
  let calls = 0;
  const result = await literaturePdfPage(f.pdf, { file: "main.tex", line: 1 }, async () => {
    calls += 1;
    return pageOutput("2");
  });
  assert.equal(result, undefined);
  assert.equal(calls, 0);
});

test("clearly older sidecars skip lookup when the PDF or source has changed", async (t) => {
  const f = await fixture(t);
  let calls = 0;
  const run: Runner = async () => { calls += 1; return pageOutput("2"); };
  const old = new Date("2025-01-01T00:00:00Z");
  await Promise.all([utimes(f.sidecar, old, old), utimes(f.source, old, old)]);
  assert.equal(await literaturePdfPage(f.pdf, { file: "main.tex", line: 1 }, run), undefined, "new PDF");
  await utimes(f.pdf, old, old);
  await utimes(f.source, new Date(), new Date());
  assert.equal(await literaturePdfPage(f.pdf, { file: "main.tex", line: 1 }, run), undefined, "changed source");
  assert.equal(calls, 0);
});

test("only positive safe integer pages from a SyncTeX result are accepted", async (t) => {
  const f = await fixture(t);
  for (const output of ["Page:3\n", pageOutput("0"), pageOutput("-1"), pageOutput("1.5"), pageOutput("9007199254740992"), "SyncTeX result begin\nnot a result\nSyncTeX result end"]) {
    assert.equal(await literaturePdfPage(f.pdf, { file: "main.tex", line: 1 }, async () => output), undefined, output);
  }
  assert.equal(await literaturePdfPage(f.pdf, { file: "main.tex", line: 1 }, async () => pageOutput("2") + pageOutput("3")), 2);
});

test("a missing executable or failed or timed-out query quietly leaves the PDF location unknown", async (t) => {
  const f = await fixture(t);
  for (const code of ["ENOENT", "ETIMEDOUT", "ERR_CHILD_PROCESS_STDIO_MAXBUFFER"]) {
    assert.equal(await literaturePdfPage(f.pdf, { file: "main.tex", line: 1 }, async () => {
      throw Object.assign(new Error(code), { code });
    }), undefined);
  }
});
