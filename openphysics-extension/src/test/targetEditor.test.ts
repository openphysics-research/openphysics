import test from "node:test";
import assert from "node:assert/strict";

import {
  parseStageFieldId,
  splitStageRows,
  SUGGESTED_STAGES_HELP,
  TARGET_FIELD_SPECS,
  targetEditorStyles,
  validateTargetReady,
} from "../panels/targetEditor";

test("validateTargetReady passes a labelled target with deliverables", () => {
  const t = { id: "a", label: "Anomaly", deliverables: ["derive X"] };
  assert.equal(validateTargetReady(t, [t]), null);
});

test("validateTargetReady flags empty deliverables at the deliverables field", () => {
  const t = { id: "a", label: "Anomaly", deliverables: [] };
  const issues = validateTargetReady(t, [t]);
  assert.ok(issues);
  assert.equal(issues.summary, "Target incomplete");
  assert.deepEqual(issues.fieldErrors.map((e) => e.field), ["deliverables"]);
});

test("validateTargetReady treats whitespace-only deliverables as empty", () => {
  const t = { id: "a", label: "Anomaly", deliverables: ["   ", ""] };
  const issues = validateTargetReady(t, [t]);
  assert.ok(issues);
  assert.deepEqual(issues.fieldErrors.map((e) => e.field), ["deliverables"]);
});

test("validateTargetReady flags an empty (whitespace) label", () => {
  const t = { id: "a", label: "  ", deliverables: ["x"] };
  const issues = validateTargetReady(t, [t]);
  assert.ok(issues);
  assert.equal(issues.fieldErrors[0].field, "label");
  assert.match(issues.fieldErrors[0].message, /empty/i);
});

test("validateTargetReady flags a duplicate label (case-insensitive), ignoring self", () => {
  const a = { id: "a", label: "Gauge", deliverables: ["x"] };
  const b = { id: "b", label: "gauge", deliverables: ["y"] };
  const issues = validateTargetReady(b, [a, b]);
  assert.ok(issues);
  assert.equal(issues.fieldErrors[0].field, "label");
  assert.match(issues.fieldErrors[0].message, /already uses/i);
});

test("validateTargetReady reports both label and deliverables problems together", () => {
  const t = { id: "a", label: "", deliverables: [] };
  const issues = validateTargetReady(t, [t]);
  assert.ok(issues);
  assert.deepEqual(issues.fieldErrors.map((e) => e.field).sort(), ["deliverables", "label"]);
});

test("validateTargetReady does not treat a target as its own duplicate", () => {
  const a = { id: "a", label: "Solo", deliverables: ["x"] };
  assert.equal(validateTargetReady(a, [a]), null);
});

test("splitStageRows preserves order while trimming and dropping blanks", () => {
  assert.deepEqual(splitStageRows(["  alpha  ", "", "beta"]), ["alpha", "beta"]);
});

test("splitStageRows accepts newline-delimited text", () => {
  assert.deepEqual(splitStageRows("first\n\n second \n"), ["first", "second"]);
});

test("suggested-Stages field carries the point-of-use explanation", () => {
  const spec = TARGET_FIELD_SPECS.find((field) => field.field === "suggested_stages");
  assert.ok(spec);
  assert.equal(spec.label, "Suggested stages");
  assert.equal(spec.help, SUGGESTED_STAGES_HELP);
  assert.match(spec.help, /gluon propagator/);
  assert.match(spec.help, /much more granular manipulations/);
});

test("parseStageFieldId parses stage:<targetId>:<index>", () => {
  assert.deepEqual(parseStageFieldId("stage:abc:2"), { targetId: "abc", index: 2 });
  assert.deepEqual(parseStageFieldId("stage:a:b:0"), { targetId: "a:b", index: 0 });
});

test("parseStageFieldId rejects non-Stage and malformed ids", () => {
  assert.equal(parseStageFieldId("target:abc:label"), null);
  assert.equal(parseStageFieldId("step:abc:0"), null);
  assert.equal(parseStageFieldId("stage:abc:x"), null);
  assert.equal(parseStageFieldId("stage:abc:-1"), null);
  assert.equal(parseStageFieldId("stage::0"), null);
});

/** The selectors of the card styles' rules, in the sheet's order, comments
 *  dropped. */
function ruleSelectors(css: string): string[] {
  return [...css.replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]+)\{[^{}]*\}/g)].map((m) => m[1].trim());
}

test("the card styles hold the incomplete-report pill and border, the border after the in-flight one", () => {
  const css = targetEditorStyles();
  const selectors = ruleSelectors(css);
  assert.ok(selectors.includes(".pill.incomplete-report"), "the pill's rule");
  const border = selectors.indexOf('.target-card[data-marker="incomplete-report"]');
  const inflight = selectors.indexOf('.target-card[data-state="inflight"]');
  assert.ok(border >= 0, "the card's border rule");
  assert.ok(inflight >= 0, "the in-flight card's border rule");
  assert.ok(border > inflight, "the incomplete-report border follows the in-flight one, which it overrides");
});
