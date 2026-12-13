import { strict as assert } from "node:assert";
import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import * as path from "node:path";
import { test, TestContext } from "node:test";

import { tryOpenSystemPdfPage } from "../literatureSystemPdf";

type Options = NonNullable<Parameters<typeof tryOpenSystemPdfPage>[2]>;
type Runner = NonNullable<Options["runner"]>;

async function fixture(t: TestContext, id = "org.kde.okular.desktop", exec = "okular %U") {
  const root = await mkdtemp(path.join(tmpdir(), "openphysics-system-pdf-"));
  t.after(async () => rm(root, { recursive: true, force: true }));
  const desktop = path.join(root, id);
  await writeFile(desktop, `[Desktop Entry]\nType=Application\nExec=${exec}\n`);
  const queries: Parameters<Runner["query"]>[] = [];
  const launches: Parameters<Runner["launch"]>[] = [];
  const runner: Runner = {
    query: async (...args) => { queries.push(args); return `${id}\n`; },
    launch: async (...args) => { launches.push(args); },
  };
  const options: Options = { platform: "linux", runner, desktopDirectories: [root] };
  return { root, desktop, runner, queries, launches, options };
}

test("recognized native default viewers receive documented one-based physical-page arguments", async (t) => {
  for (const [id, program, args] of [
    ["org.kde.okular.desktop", "okular", ["--page", "3"]],
    ["okularApplication_pdf.desktop", "okular", ["--page", "3"]],
    ["org.gnome.Evince.desktop", "evince", ["--page-index=3"]],
    ["evince.desktop", "evince", ["--page-index=3"]],
  ] as const) {
    const f = await fixture(t, id, `${program} %U`);
    const pdf = "/papers/space and #hash $(literal).PDF";
    assert.equal(await tryOpenSystemPdfPage(pdf, 3, f.options), true);
    assert.deepEqual(f.launches, [[program, [...args, pdf]]]);
    assert.equal(f.queries.length, 1);
    const [command, queryArgs, queryOptions] = f.queries[0];
    assert.equal(command, "xdg-mime");
    assert.deepEqual(queryArgs, ["query", "default", "application/pdf"]);
    assert.equal(queryOptions.shell, false);
    assert.ok(Number(queryOptions.timeout) > 0 && Number(queryOptions.timeout) <= 2000);
    assert.equal(queryOptions.killSignal, "SIGKILL");
    assert.ok(Number(queryOptions.maxBuffer) <= 4096);
  }
});

test("page one is passed to Evince unchanged rather than interpreted as a printed page label", async (t) => {
  const f = await fixture(t, "org.gnome.Evince.desktop", "/usr/bin/evince %U");
  assert.equal(await tryOpenSystemPdfPage("/paper.pdf", 1, f.options), true);
  assert.deepEqual(f.launches, [["/usr/bin/evince", ["--page-index=1", "/paper.pdf"]]]);
});

test("unsupported platforms and malformed paths/pages skip association lookup", async (t) => {
  const f = await fixture(t);
  for (const platform of ["win32", "darwin", "freebsd"]) {
    assert.equal(await tryOpenSystemPdfPage("/paper.pdf", 1, { ...f.options, platform }), false);
  }
  for (const pdf of ["paper.pdf", "file:///paper.pdf", "C:\\paper.pdf", "/paper.txt", "/paper\0.pdf"]) {
    assert.equal(await tryOpenSystemPdfPage(pdf, 1, f.options), false);
  }
  for (const page of [0, -1, 1.5, NaN, Infinity, 2147483648, Number.MAX_SAFE_INTEGER + 1]) {
    assert.equal(await tryOpenSystemPdfPage("/paper.pdf", page, f.options), false);
  }
  assert.equal(f.queries.length, 0);
  assert.equal(f.launches.length, 0);
});

test("unknown or malformed desktop IDs never launch a program", async (t) => {
  const f = await fixture(t);
  for (const id of ["", "firefox.desktop", "org.kde.okular.desktop\nevince.desktop", "../org.kde.okular.desktop", "toString"]) {
    f.runner.query = async () => id;
    assert.equal(await tryOpenSystemPdfPage("/paper.pdf", 2, f.options), false);
  }
  assert.equal(f.launches.length, 0);
});

test("a customized, Flatpak, hidden, or invalid desktop entry leaves ordinary OS opening available", async (t) => {
  const f = await fixture(t);
  for (const contents of [
    "[Desktop Entry]\nType=Application\nExec=flatpak run org.kde.okular %U\n",
    "[Desktop Entry]\nType=Application\nExec=custom-okular %U\n",
    "[Desktop Entry]\nType=Application\nExec=okular --custom %U\n",
    "[Desktop Entry]\nType=Application\nExec=okular %U\nHidden=true\n",
    "[Desktop Entry]\nType=Application\nExec=okular %U\nTerminal=true\n",
    "[Desktop Entry]\nType=Application\nExec=okular %U\nPath=/custom\n",
    "[Desktop Entry]\nType=Application\nExec=okular %U\nExec=other %U\n",
    "[Desktop Entry]\nType=Application\nExec=okular %U\n[Desktop Entry]\nType=Application\nExec=other %U\n",
    "[Desktop Entry]\nType=Link\nExec=okular %U\n",
    "[Desktop Action Open]\nType=Application\nExec=okular %U\n",
  ]) {
    await writeFile(f.desktop, contents);
    assert.equal(await tryOpenSystemPdfPage("/paper.pdf", 2, f.options), false, contents);
  }
  assert.equal(f.launches.length, 0);
});

test("the first desktop entry overrides later installations, including when it disables the viewer", async (t) => {
  const f = await fixture(t);
  const user = path.join(f.root, "user");
  await mkdir(user);
  const options = { ...f.options, desktopDirectories: [user, f.root] };
  assert.equal(await tryOpenSystemPdfPage("/paper.pdf", 1, options), true, "a missing user entry allows the system entry");
  await writeFile(path.join(user, "org.kde.okular.desktop"), "[Desktop Entry]\nType=Application\nExec=flatpak run org.kde.okular %U\n");
  assert.equal(await tryOpenSystemPdfPage("/paper.pdf", 1, options), false, "an override must not fall through to the native system install");
  assert.equal(f.launches.length, 1);
});

test("missing entries, association lookup failures, and executable failures return false", async (t) => {
  const f = await fixture(t);
  assert.equal(await tryOpenSystemPdfPage("/paper.pdf", 1, { ...f.options, desktopDirectories: [] }), false);
  const query = f.runner.query;
  f.runner.query = async () => { throw Object.assign(new Error("not installed"), { code: "ENOENT" }); };
  assert.equal(await tryOpenSystemPdfPage("/paper.pdf", 1, f.options), false);
  f.runner.query = query;
  f.runner.launch = async () => { throw Object.assign(new Error("viewer unavailable"), { code: "ENOENT" }); };
  assert.equal(await tryOpenSystemPdfPage("/paper.pdf", 1, f.options), false);
});

test("a stuck association lookup has its own deadline even if the runner does not settle", async (t) => {
  const f = await fixture(t);
  f.runner.query = async () => new Promise<string>(() => {});
  assert.equal(await tryOpenSystemPdfPage("/paper.pdf", 1, f.options), false);
  assert.equal(f.launches.length, 0);
});
