import test from "node:test";
import assert from "node:assert/strict";
import { tmpDir } from "./backendFixture";
import * as fs from "fs";
import * as path from "path";
import { detectAuthoringModeFromPath } from "../mode";

function makeTempRoot(): string {
  return tmpDir("openphysics-mode-");
}

test("detectAuthoringModeFromPath returns authoring when marker is present and valid", () => {
  const root = makeTempRoot();
  const dir = path.join(root, ".openphysics-marker");
  fs.mkdirSync(dir);
  fs.writeFileSync(
    path.join(dir, "marker.json"),
    JSON.stringify({ kind: "openphysics-source-root", marker_version: 1 })
  );
  assert.equal(detectAuthoringModeFromPath(root), "authoring");
});

test("detectAuthoringModeFromPath returns preview when marker is missing", () => {
  const root = makeTempRoot();
  assert.equal(detectAuthoringModeFromPath(root), "preview");
});

test("detectAuthoringModeFromPath returns preview when marker has wrong kind", () => {
  const root = makeTempRoot();
  const dir = path.join(root, ".openphysics-marker");
  fs.mkdirSync(dir);
  fs.writeFileSync(path.join(dir, "marker.json"), JSON.stringify({ kind: "other" }));
  assert.equal(detectAuthoringModeFromPath(root), "preview");
});

test("detectAuthoringModeFromPath returns preview when marker is not JSON", () => {
  const root = makeTempRoot();
  const dir = path.join(root, ".openphysics-marker");
  fs.mkdirSync(dir);
  fs.writeFileSync(path.join(dir, "marker.json"), "not json");
  assert.equal(detectAuthoringModeFromPath(root), "preview");
});

test("detectAuthoringModeFromPath returns preview for undefined root", () => {
  assert.equal(detectAuthoringModeFromPath(undefined), "preview");
});

test("the project-setup welcome is gated off in authoring mode", () => {
  // Regression guard: `816cf01` ("clean up the front page") dropped the authoring
  // gating, so opening the install repo surfaced the "Set Up OpenPhysics" button.
  // The viewsWelcome entry linking to `openphysics.initializeProject` must be
  // gated `!openphysics.authoringMode` (npm runs the test from the package root).
  const pkg = JSON.parse(
    fs.readFileSync(path.join(process.cwd(), "package.json"), "utf8")
  );
  const welcome = (
    pkg.contributes.viewsWelcome as Array<{ view: string; contents: string; when?: string }>
  ).filter(
    (w) => w.view === "openphysics.statusView" && w.contents.includes("initializeProject")
  );
  assert.ok(welcome.length > 0, "expected a Set-Up viewsWelcome entry to exist");
  for (const entry of welcome) {
    assert.match(
      entry.when ?? "",
      /!\s*openphysics\.authoringMode/,
      "the project-setup welcome must be gated `!openphysics.authoringMode`"
    );
  }
});
