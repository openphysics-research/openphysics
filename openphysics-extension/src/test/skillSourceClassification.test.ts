import test from "node:test";
import assert from "node:assert/strict";
import {
  classifySkillSourcePath,
  describeField,
  schemaFileCandidates,
} from "../skillSource/fieldMap";

// Mirrors `tests/unit/skills/test_predicate_authoring_surface.py` and
// `skills/diagnostics.py::_classify` — the two classifiers must agree, since
// the extension is the in-editor half of the same validation contract.

test("guides classify as their own block kind", () => {
  assert.deepEqual(classifySkillSourcePath("skill-source/guides/openphysics.md"), {
    blockKind: "guide",
  });
  assert.deepEqual(classifySkillSourcePath("skill-source\\guides\\help.md"), {
    blockKind: "guide",
  });
});

test("a guide's provides_tools resolves against the tool catalog", () => {
  const descriptor = describeField({ blockKind: "guide" }, "provides_tools");
  assert.ok(descriptor);
  assert.equal(descriptor?.unresolvedDiagnostic, "unresolved_tool_id");
});

test("an author-created fragment kind classifies from its folder", () => {
  assert.deepEqual(
    classifySkillSourcePath("skill-source/fragments/review_note/cite_source.md"),
    { blockKind: "fragment", fragmentKind: "review_note" },
  );
});

test("schema lookup names the per-kind file first and the universal one as fallback", () => {
  assert.deepEqual(
    schemaFileCandidates({ blockKind: "fragment", fragmentKind: "behavior_rule" }),
    ["fragment-behavior-rule.schema.json", "fragment.schema.json"],
  );
  assert.deepEqual(
    schemaFileCandidates({ blockKind: "fragment", fragmentKind: "review_note" }),
    ["fragment-review-note.schema.json", "fragment.schema.json"],
  );
  assert.deepEqual(schemaFileCandidates({ blockKind: "guide" }), [
    "skill-block-guide.schema.json",
  ]);
});
