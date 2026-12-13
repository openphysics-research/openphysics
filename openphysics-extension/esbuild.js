const esbuild = require("esbuild");
const fs = require("fs");
const path = require("path");

// `--no-sourcemap` is the release compile (tools/build.sh): the packaged
// extension carries no source maps (distribution.md §The Artifact). The
// default keeps them for debugging in the Extension Development Host.
const sourcemap = !process.argv.includes("--no-sourcemap");
const BUNDLES = ["dist/extension.js", "dist/webview/graph.js", "dist/webview/smartfield.js", "dist/webview/sharing.js", "dist/webview/sharing.css"];

// Webview-served vendor assets. Webviews cannot load from node_modules in a
// packaged .vsix (the files list ships dist/ + media/ only), so the build
// copies exactly what the panels request into dist/webview-vendor/.
// katex.min.css resolves url(fonts/...) relative to itself, so the fonts dir
// must sit beside it.
const WEBVIEW_VENDOR = [
  ["katex/dist/katex.min.js", "katex/katex.min.js"],
  ["katex/dist/katex.min.css", "katex/katex.min.css"],
  ["katex/dist/fonts", "katex/fonts"],
  ["katex/LICENSE", "katex/LICENSE.txt"],
  ["cytoscape/LICENSE", "graph-licenses/cytoscape.txt"],
  // The shared reader is bundled into the webview scripts; preserve the
  // licenses of its runtime dependencies alongside those scripts.
  ...["markdown-it", "entities", "linkify-it", "mdurl"].map(
    (pkg) => [`${pkg}/LICENSE`, `reader-licenses/${pkg}.txt`],
  ),
  ["punycode.js/LICENSE-MIT.txt", "reader-licenses/punycode.js.txt"],
  ["uc.micro/LICENSE.txt", "reader-licenses/uc.micro.txt"],
  ["picomatch/LICENSE", "pdf-licenses/picomatch.txt"],
  ["diff/LICENSE", "diff-licenses/diff.txt"],
];

// The repo is an npm workspace, so a package may sit in the extension's own
// node_modules or hoisted at the repo root. Resolving through Node's module
// resolution finds it in either layout; a __dirname-relative path misses the
// hoisted case.
function vendorSource(spec) {
  const [pkg, ...rest] = spec.split("/");
  // Some dependencies export their entry point but not package.json. Walk up
  // from that resolved entry so this also works with workspace hoisting.
  let root = path.dirname(require.resolve(pkg));
  for (;;) {
    const manifest = path.join(root, "package.json");
    if (fs.existsSync(manifest) && JSON.parse(fs.readFileSync(manifest, "utf8")).name === pkg) {
      return path.join(root, ...rest);
    }
    const parent = path.dirname(root);
    if (parent === root) throw new Error(`Cannot find package root for ${pkg}`);
    root = parent;
  }
}

// A release compile into a dist/ left by a dev compile would otherwise still
// hold the dev maps, and the files whitelist packages dist/ whole.
function removeStaleMaps() {
  if (sourcemap) return;
  for (const bundle of BUNDLES) fs.rmSync(path.join(__dirname, `${bundle}.map`), { force: true });
}

function copyWebviewVendor() {
  for (const [source, target] of WEBVIEW_VENDOR) {
    const from = vendorSource(source);
    const to = path.join(__dirname, "dist", "webview-vendor", target);
    fs.mkdirSync(path.dirname(to), { recursive: true });
    fs.cpSync(from, to, { recursive: true });
  }
  fs.cpSync(path.join(__dirname, "vendor", "reader"),
    path.join(__dirname, "dist", "webview-vendor", "reader"), { recursive: true });
}

Promise.all([
  esbuild.build({
    entryPoints: ["src/extension.ts"],
    bundle: true,
    outfile: "dist/extension.js",
    external: ["vscode"],
    format: "cjs",
    platform: "node",
    target: "node18",
    sourcemap
  }),
  // Graph viewer webview bundle (loaded as a <script> from dist/, so it must
  // be self-contained; cytoscape rides inside rather than webview-vendor).
  esbuild.build({
    entryPoints: ["src/webview/graph/main.ts"],
    bundle: true,
    outfile: "dist/webview/graph.js",
    format: "iife",
    platform: "browser",
    target: "es2020",
    sourcemap
  }),
  esbuild.build({
    entryPoints: ["src/webview/sharing/main.ts"],
    bundle: true,
    outfile: "dist/webview/sharing.js",
    format: "iife",
    platform: "browser",
    target: "es2020",
    sourcemap
  }),
  // Smart-field runtime, shared by every panel with an editable surface. It
  // installs window.OPSmartField and carries the tokenizer the graph bundle
  // uses, so both render the same markup the same way. KaTeX stays a
  // webview-vendor <script> the panel loads beside it, as the graph viewer does.
  esbuild.build({
    entryPoints: ["src/webview/smartfield/main.ts"],
    bundle: true,
    outfile: "dist/webview/smartfield.js",
    format: "iife",
    platform: "browser",
    target: "es2020",
    sourcemap
  })
]).then(copyWebviewVendor).then(removeStaleMaps).catch((error) => { console.error(error); process.exit(1); });
