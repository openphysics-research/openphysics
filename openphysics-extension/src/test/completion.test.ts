import test from "node:test";
import assert from "node:assert/strict";
import { BackendClient } from "../backendClient";
import { AuthoringCatalog } from "../skillSource/catalog";
import { computeCompletionPayload } from "../skillSource/completionLogic";
import type { SkillAuthoringCatalog } from "../types";

const ROLE_DOC = `---
role_id: deriver
display_name: Deriver
startup_contract:
  - startup_step.read_project_guidance
  - startup_step.call_get_startup_brief
primary_tools:
  - get_context
  - search_graph
---

# Body
`;

const FLOW_EMPTY_ROLE_DOC = `---
role_id: deriver
display_name: Deriver
startup_contract: []
---

# Body
`;

const BLOCK_EMPTY_ROLE_DOC = `---
role_id: deriver
display_name: Deriver
startup_contract:
  -
---

# Body
`;

const SUBSTITUTION_DOC = `---
role_id: deriver
display_name: Deriver
startup_contract: []
---

# Body
Use {{`;

const FRONTMATTER_SUBSTITUTION_DOC = `---
role_id: deriver
display_name: "{{
"
startup_contract: []
---

# Body
`;

function makeCatalog(): SkillAuthoringCatalog {
  return {
    registry_revision: 1,
    fragments: [
      {
        kind: "startup_step",
        id: "startup_step.read_project_guidance",
        display_name: "Read project guidance",
        summary: "Read the project guidance file.",
        source_path: "skill-source/fragments/startup_step/read_project_guidance.md",
      },
      {
        kind: "startup_step",
        id: "startup_step.inspect_target_state",
        display_name: "Inspect target state",
        summary: "Inspect the target node state.",
        source_path: "skill-source/fragments/startup_step/inspect_target_state.md",
      },
      {
        kind: "behavior_rule",
        id: "behavior_rule.escalate_on_unbounded_work",
        display_name: "Escalate on unbounded work",
        summary: "Escalate when work cannot be bounded.",
        source_path: "skill-source/fragments/behavior_rule/escalate_on_unbounded_work.md",
      },
    ],
    skill_blocks: [],
    tools: [
      { id: "get_context", display_name: "get_context", summary: "Get node context." },
      { id: "search_graph", display_name: "search_graph", summary: "Search the graph." },
      { id: "store_node", display_name: "store_node", summary: "Store a node." },
    ],
    state_subscriptions: [],
    substitutions: [
      {
        token: "capabilities",
        summary: "Compose-time list of attached capability skill blocks.",
        owning_capability: null,
      },
      {
        token: "mathematica:libraries",
        summary: "Available Mathematica libraries.",
        owning_capability: "mathematica",
      },
    ],
  };
}

async function makeStubCatalog(): Promise<AuthoringCatalog> {
  const payload = makeCatalog();
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async () => new Response(JSON.stringify(payload), { status: 200 }),
  });
  const catalog = new AuthoringCatalog(client);
  await catalog.refresh();
  return catalog;
}

test("computeCompletionPayload returns startup_step fragments inside startup_contract", async () => {
  const catalog = await makeStubCatalog();
  const offset = ROLE_DOC.indexOf("call_get_startup_brief");
  const result = computeCompletionPayload(
    ROLE_DOC,
    offset,
    "skill-source/roles/deriver.md",
    catalog,
  );
  assert.ok(result);
  const ids = result.entries.map(e => e.id).sort();
  assert.deepEqual(ids, [
    "startup_step.inspect_target_state",
    "startup_step.read_project_guidance",
  ]);
});

test("computeCompletionPayload returns tools inside primary_tools", async () => {
  const catalog = await makeStubCatalog();
  const offset = ROLE_DOC.indexOf("search_graph");
  const result = computeCompletionPayload(
    ROLE_DOC,
    offset,
    "skill-source/roles/deriver.md",
    catalog,
  );
  assert.ok(result);
  const ids = result.entries.map(e => e.id).sort();
  assert.deepEqual(ids, ["get_context", "search_graph", "store_node"]);
});

test("computeCompletionPayload returns fragments inside empty flow list", async () => {
  const catalog = await makeStubCatalog();
  const offset = FLOW_EMPTY_ROLE_DOC.indexOf("[]") + 1;
  const result = computeCompletionPayload(
    FLOW_EMPTY_ROLE_DOC,
    offset,
    "skill-source/roles/deriver.md",
    catalog,
  );
  assert.ok(result);
  const ids = result.entries.map(e => e.id).sort();
  assert.deepEqual(ids, [
    "startup_step.inspect_target_state",
    "startup_step.read_project_guidance",
  ]);
  assert.equal(result.range.start, offset);
  assert.equal(result.range.end, offset);
});

test("computeCompletionPayload returns fragments inside empty block list item", async () => {
  const catalog = await makeStubCatalog();
  const offset = BLOCK_EMPTY_ROLE_DOC.indexOf("  -") + "  -".length;
  const result = computeCompletionPayload(
    BLOCK_EMPTY_ROLE_DOC,
    offset,
    "skill-source/roles/deriver.md",
    catalog,
  );
  assert.ok(result);
  const ids = result.entries.map(e => e.id).sort();
  assert.deepEqual(ids, [
    "startup_step.inspect_target_state",
    "startup_step.read_project_guidance",
  ]);
  assert.equal(result.range.start, offset);
  assert.equal(result.range.end, offset);
});

test("computeCompletionPayload returns null in body", async () => {
  const catalog = await makeStubCatalog();
  const offset = ROLE_DOC.indexOf("# Body");
  const result = computeCompletionPayload(
    ROLE_DOC,
    offset,
    "skill-source/roles/deriver.md",
    catalog,
  );
  assert.equal(result, null);
});

test("computeCompletionPayload returns substitutions after opening braces in body", async () => {
  const catalog = await makeStubCatalog();
  const offset = SUBSTITUTION_DOC.length;
  const result = computeCompletionPayload(
    SUBSTITUTION_DOC,
    offset,
    "skill-source/roles/deriver.md",
    catalog,
  );
  assert.ok(result);
  const ids = result.entries.map(e => e.id).sort();
  assert.deepEqual(ids, ["{{capabilities}}", "{{mathematica:libraries}}"]);
  const capabilities = result.entries.find(e => e.id === "{{capabilities}}");
  assert.equal(capabilities?.kind, "substitution");
  assert.equal(capabilities?.insertText, "capabilities}}");
  assert.equal(capabilities?.filterText, "capabilities");
  assert.equal(result.range.start, offset);
  assert.equal(result.range.end, offset);
});

test("computeCompletionPayload replaces partial substitution token and appends closing braces", async () => {
  const catalog = await makeStubCatalog();
  const doc = SUBSTITUTION_DOC + "cap";
  const offset = doc.length;
  const result = computeCompletionPayload(
    doc,
    offset,
    "skill-source/roles/deriver.md",
    catalog,
  );
  assert.ok(result);
  const capabilities = result.entries.find(e => e.id === "{{capabilities}}");
  assert.equal(capabilities?.insertText, "capabilities}}");
  assert.equal(result.range.start, offset - "cap".length);
  assert.equal(result.range.end, offset);
});

test("computeCompletionPayload preserves existing substitution closing braces", async () => {
  const catalog = await makeStubCatalog();
  const doc = SUBSTITUTION_DOC + "cap}}";
  const offset = doc.indexOf("}}");
  const result = computeCompletionPayload(
    doc,
    offset,
    "skill-source/roles/deriver.md",
    catalog,
  );
  assert.ok(result);
  const capabilities = result.entries.find(e => e.id === "{{capabilities}}");
  assert.equal(capabilities?.insertText, "capabilities");
  assert.equal(result.range.start, offset - "cap".length);
  assert.equal(result.range.end, offset);
});

test("computeCompletionPayload returns null for substitutions in frontmatter", async () => {
  const catalog = await makeStubCatalog();
  const offset = FRONTMATTER_SUBSTITUTION_DOC.indexOf("{{") + "{{".length;
  const result = computeCompletionPayload(
    FRONTMATTER_SUBSTITUTION_DOC,
    offset,
    "skill-source/roles/deriver.md",
    catalog,
  );
  assert.equal(result, null);
});

test("computeCompletionPayload returns null for non-skill-source paths", async () => {
  const catalog = await makeStubCatalog();
  const offset = ROLE_DOC.indexOf("get_context");
  const result = computeCompletionPayload(
    ROLE_DOC,
    offset,
    "README.md",
    catalog,
  );
  assert.equal(result, null);
});
