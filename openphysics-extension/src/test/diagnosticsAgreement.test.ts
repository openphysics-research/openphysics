import test from "node:test";
import assert from "node:assert/strict";
import * as fs from "fs";
import * as path from "path";
import { BackendClient } from "../backendClient";
import { AuthoringCatalog } from "../skillSource/catalog";
import { SchemaSet, SkillDiagnostic, validateSkillSource } from "../skillSource/diagnostics";
import { SkillBlockKind } from "../skillSource/fieldMap";
import type { SkillAuthoringCatalog } from "../types";

const REPO_ROOT = path.resolve(__dirname, "..", "..", "..");
const FIXTURES_DIR = path.join(REPO_ROOT, "tests", "fixtures", "skill_diagnostics");
// No daemon here, so the schemas root cannot come from the authoring catalog:
// this suite reads the checkout's package-data tree directly.
const SCHEMA_DIR = path.join(REPO_ROOT, "src", "openphysics", "skill-source", "schemas");
const CLASSES_FILE = path.join(SCHEMA_DIR, "diagnostic-classes.json");

const SCHEMA_FILES: Record<string, string> = {
  "block:role": "skill-block-role.schema.json",
  "block:capability": "skill-block-capability.schema.json",
  "block:canon": "skill-block-canon.schema.json",
  "fragment:startup_step": "fragment-startup-step.schema.json",
  "fragment:behavior_rule": "fragment-behavior-rule.schema.json",
  "fragment:deliverable_kind": "fragment-deliverable-kind.schema.json",
  "fragment:failure_mode": "fragment-failure-mode.schema.json",
  "fragment:handoff_slot": "fragment-handoff-slot.schema.json",
  "fragment:tool_group": "fragment-tool-group.schema.json",
};

class FsSchemaSet implements SchemaSet {
  forBlockKind(kind: SkillBlockKind, fragmentKind?: string): object | null {
    const lookupKey = kind === "fragment"
      ? `fragment:${fragmentKind ?? ""}`
      : `block:${kind}`;
    const file = SCHEMA_FILES[lookupKey];
    if (!file) {
      return null;
    }
    try {
      const raw = fs.readFileSync(path.join(SCHEMA_DIR, file), "utf8");
      return JSON.parse(raw) as object;
    } catch {
      return null;
    }
  }
}

function makeStubCatalog(): AuthoringCatalog {
  const payload: SkillAuthoringCatalog = {
    registry_revision: 1,
    fragments: [
      {
        kind: "startup_step",
        id: "startup_step.read_project_guidance",
        display_name: "Read project guidance",
        summary: "",
        source_path: "skill-source/fragments/startup_step/read_project_guidance.md",
      },
    ],
    skill_blocks: [],
    tools: [{ id: "get_context", display_name: "get_context", summary: "" }],
    state_subscriptions: [],
    substitutions: [],
  };
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async () => new Response(JSON.stringify(payload), { status: 200 }),
  });
  const catalog = new AuthoringCatalog(client, { initial: payload });
  return catalog;
}

const COMPLETE_ROLE_DOC = `---
block_id: role.deriver
kind: role
role_id: deriver
display_name: Deriver
role_summary: Derives results.
delegation_summary: Delegate bounded derivation work.
startup_contract: []
startup_state_subscription: []
primary_tools: []
caller_passes: []
role_returns: []
max_words: 500
---

Body.
`;

interface ExpectedDiagnostic {
  class: string;
  severity: string;
  field: string;
  value: string;
  source_relative_path: string;
}

const classes = (
  JSON.parse(fs.readFileSync(CLASSES_FILE, "utf8")) as { classes: string[] }
).classes;

test("every diagnostic class has a fixture directory", () => {
  for (const cls of classes) {
    const dir = path.join(FIXTURES_DIR, cls);
    assert.ok(fs.existsSync(dir), `missing fixture for class ${cls}`);
    assert.ok(fs.existsSync(path.join(dir, "input.md")));
    assert.ok(fs.existsSync(path.join(dir, "expected.json")));
  }
});

test("no fixture directory uses an undeclared class", () => {
  const dirs = fs.readdirSync(FIXTURES_DIR).filter(name =>
    fs.statSync(path.join(FIXTURES_DIR, name)).isDirectory()
  );
  for (const dir of dirs) {
    assert.ok(classes.includes(dir), `fixture '${dir}' is not in diagnostic-classes.json`);
  }
});

for (const cls of classes) {
  test(`TS validator emits ${cls} on its fixture`, () => {
    const dir = path.join(FIXTURES_DIR, cls);
    const input = fs.readFileSync(path.join(dir, "input.md"), "utf8");
    const expected = JSON.parse(fs.readFileSync(path.join(dir, "expected.json"), "utf8")) as ExpectedDiagnostic;
    const catalog = makeStubCatalog();
    const diagnostics = validateSkillSource(input, expected.source_relative_path, catalog, new FsSchemaSet());
    const matching = diagnostics.find((d: SkillDiagnostic) => d.class === expected.class);
    assert.ok(
      matching,
      `expected a ${expected.class} diagnostic, got: ${diagnostics.map(d => d.class).join(", ") || "<none>"}`,
    );
    assert.equal(matching.severity, expected.severity);
    if (expected.field) {
      assert.equal(matching.field, expected.field, `field mismatch on ${cls}`);
    }
    if (expected.value) {
      assert.equal(matching.value, expected.value, `value mismatch on ${cls}`);
    }
  });
}

test("schema diagnostics use the scalar range instead of the full frontmatter range", () => {
  const input = COMPLETE_ROLE_DOC.replace("max_words: 500", "max_words: \"many\"");
  const catalog = makeStubCatalog();
  const diagnostics = validateSkillSource(
    input,
    "skill-source/roles/deriver.md",
    catalog,
    new FsSchemaSet(),
  );

  const matching = diagnostics.find(d => d.class === "type_mismatch" && d.field === "max_words");
  assert.ok(matching);
  assert.equal(input.slice(matching.range.start, matching.range.end), "\"many\"");
});

test("schema enum diagnostics use the list item range", () => {
  const input = COMPLETE_ROLE_DOC.replace(
    "startup_contract: []",
    "startup_contract:\n  - startup_step.typo",
  );
  const catalog = makeStubCatalog();
  const diagnostics = validateSkillSource(
    input,
    "skill-source/roles/deriver.md",
    catalog,
    new FsSchemaSet(),
  );

  const matching = diagnostics.find(d => d.class === "type_mismatch" && d.field === "startup_contract");
  assert.ok(matching);
  assert.equal(input.slice(matching.range.start, matching.range.end), "startup_step.typo");
});
