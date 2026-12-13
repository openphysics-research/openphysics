import test from "node:test";
import assert from "node:assert/strict";
import {
  PROJECT_PAGE_PATHS,
  isProjectPagePath,
  settingNameOf,
  showsLiterally,
  stagedConventionItems,
  stagedSettingEntries,
  stagedSettingHome,
  stagedValueText,
} from "../stagedSettings";

test("project field membership uses the two exact names", () => {
  assert.deepEqual(PROJECT_PAGE_PATHS, ["research_question", "conventions"]);
  for (const path of PROJECT_PAGE_PATHS) {
    assert.equal(isProjectPagePath(path), true);
  }
  for (const path of ["provider", "conventions.extra", '"research_question"']) {
    assert.equal(isProjectPagePath(path), false);
  }
});

test("literal values are determined by the suffix or exact last segment", () => {
  for (const path of [
    "integration.uv_path", "capabilities.maple.routing_command", "tex_dirs",
    "capabilities.python3.interpreter", "capabilities.maple.executable",
    "capabilities.latex.engine", "restricted_symbols",
  ]) {
    assert.equal(showsLiterally(path), true, path);
  }
  for (const path of [
    "operating_mode", "integration.user_name", "integration.uv_path.label",
    "engine_path_extra", "external_engine", "command", "capabilities.engineering",
  ]) {
    assert.equal(showsLiterally(path), false, path);
  }
});

test("staged values format switches, lists, empty values, objects, and other values", () => {
  const cases: Array<[unknown, string]> = [
    [true, "on"], [false, "off"],
    [[" $x$ ", "", "  ", 2, false, null, { x: 1 }, [3]], ' $x$  · "" · "" · 2 · false · null · {"x":1} · [3]'],
    [null, "(not set)"], [undefined, "(not set)"], [[], "(not set)"], [{}, "(not set)"],
    ["", "(not set)"], [" \t\n", "(not set)"], [{ x: 1 }, '{"x":1}'], [0, "0"],
    ["  As written  ", "  As written  "],
  ];
  for (const [value, expected] of cases) {
    assert.equal(stagedValueText(value), expected);
  }
});

test("conventions trim their lines, drop blanks, and remove one bullet", () => {
  assert.deepEqual(
    stagedConventionItems("  -   Natural units \n\n\t* Mostly minus\n •   First convention  \n- - Keep one"),
    ["Natural units", "Mostly minus", "First convention", "- Keep one"],
  );
  assert.deepEqual(stagedConventionItems(["", "alpha\nbeta", " \t", "gamma\u2028delta"]), [
    "alpha", "beta", "gamma", "delta",
  ]);
  assert.deepEqual(stagedConventionItems(["alpha", { x: 1 }, false, null]), [
    "alpha", '{"x":1}', "false", "null",
  ]);
  assert.deepEqual(stagedConventionItems({ x: 1 }), ['{"x":1}']);
  assert.deepEqual(stagedConventionItems([]), []);
});

test("conventions recognize every Python line boundary, including CRLF", () => {
  const separators = ["\n", "\r", "\r\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"];
  for (const separator of separators) {
    assert.deepEqual(stagedConventionItems(`- first${separator} * second`), ["first", "second"]);
  }
  assert.deepEqual(stagedConventionItems("\uFEFFvalue\uFEFF\n\x1fvalue\x1f"), ["value", "\x1fvalue\x1f"]);
});

test("served names decode a JSON string literal and retain other keys", () => {
  for (const key of ["workflow.max_rounds", '"unterminated', '"valid"suffix', "__proto__"]) {
    assert.equal(settingNameOf(key), key);
  }
  assert.equal(settingNameOf('"research_question"'), "research_question");
  assert.equal(settingNameOf(JSON.stringify("a\ud800")), "a\ud800");
});

test("project, staff, and listed fields take precedence over their families", () => {
  const sectionOfField = (path: string) => new Map([
    ["research_question", "project"], ["conventions", "project"], ["staff", "advanced"],
    ["logging.file", "integration"], ["capabilities.latex.engine", "advanced"],
  ]).get(path);
  for (const path of PROJECT_PAGE_PATHS) {
    assert.deepEqual(stagedSettingHome(path, sectionOfField), { panel: "project" });
  }
  assert.deepEqual(stagedSettingHome("staff", sectionOfField), { panel: "settings", group: "staffing" });
  assert.deepEqual(stagedSettingHome("logging.file", sectionOfField), { panel: "settings", group: "integration" });
  assert.deepEqual(stagedSettingHome("capabilities.latex.engine", sectionOfField), { panel: "settings", group: "advanced" });
  assert.deepEqual(stagedSettingHome("capabilities.latex.engine"), {
    panel: "settings", group: "capabilities", capabilityId: "latex",
  });
});

test("unlisted settings use exact family names and default to advanced", () => {
  for (const [family, group] of [
    ["integration", "integration"], ["workflow", "workflow"], ["digester", "workflow"],
    ["curator", "automation"], ["logging", "diagnostics"], ["summaries", "advanced"],
    ["search_weights", "advanced"],
  ]) {
    for (const path of [family, `${family}.unlisted`]) {
      assert.deepEqual(stagedSettingHome(path), { panel: "settings", group }, path);
    }
  }
  for (const path of ["unknown.path", "workflows.max_rounds", "capabilities.latex", "__proto__", "constructor"]) {
    assert.deepEqual(stagedSettingHome(path), { panel: "settings", group: "advanced" }, path);
  }
});

test("entries keep served order and keys while classifying their decoded names", () => {
  const fields: Record<string, unknown> = {
    '"workflow.max_rounds"': 3,
    '"research_question"': "$x$?",
    '"__proto__"': "hostile key",
    ['__proto__']: "raw hostile key",
  };
  assert.deepEqual(stagedSettingEntries(fields, path => new Map([["workflow.max_rounds", "automation"]]).get(path)), [
    { key: '"workflow.max_rounds"', name: "workflow.max_rounds", panel: "settings", group: "automation", text: "3", literal: false },
    { key: '"research_question"', name: "research_question", panel: "project", text: "$x$?", literal: false },
    { key: '"__proto__"', name: "__proto__", panel: "settings", group: "advanced", text: "hostile key", literal: false },
    { key: "__proto__", name: "__proto__", panel: "settings", group: "advanced", text: "raw hostile key", literal: false },
  ]);
});

test("entries carry the staff patch, normalized conventions, and literal capability values", () => {
  const staff = { calculator: { model: "model", effort: null } };
  assert.deepEqual(stagedSettingEntries({
    staff,
    conventions: "* first\n-second",
    '"capabilities.latex.engine"': "$latex$",
  }), [
    { key: "staff", name: "staff", panel: "settings", group: "staffing", text: JSON.stringify(staff), staff, literal: false },
    { key: "conventions", name: "conventions", panel: "project", text: "* first\n-second", items: ["first", "-second"], literal: false },
    { key: '"capabilities.latex.engine"', name: "capabilities.latex.engine", panel: "settings",
      group: "capabilities", capabilityId: "latex", text: "$latex$", literal: true },
  ]);
  assert.deepEqual(stagedSettingEntries({}), []);
});
