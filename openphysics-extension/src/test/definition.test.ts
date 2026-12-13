import test from "node:test";
import assert from "node:assert/strict";
import { BackendClient } from "../backendClient";
import { AuthoringCatalog } from "../skillSource/catalog";
import { computeDefinition } from "../skillSource/definitionLogic";
import type { SkillAuthoringCatalog } from "../types";

const ROLE_DOC = `---
role_id: deriver
display_name: Deriver
startup_contract:
  - startup_step.read_project_guidance
primary_tools:
  - get_context
---

# Body
`;

async function makeCatalog(): Promise<AuthoringCatalog> {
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
  const catalog = new AuthoringCatalog(client);
  await catalog.refresh();
  return catalog;
}

test("computeDefinition resolves a fragment id to its source path", async () => {
  const catalog = await makeCatalog();
  const offset = ROLE_DOC.indexOf("read_project_guidance");
  const result = computeDefinition(ROLE_DOC, offset, "skill-source/roles/deriver.md", catalog);
  assert.ok(result);
  assert.equal(
    result.sourcePath,
    "skill-source/fragments/startup_step/read_project_guidance.md",
  );
});

test("computeDefinition returns null on a tool id (no source_path)", async () => {
  const catalog = await makeCatalog();
  const offset = ROLE_DOC.indexOf("get_context");
  const result = computeDefinition(ROLE_DOC, offset, "skill-source/roles/deriver.md", catalog);
  assert.equal(result, null);
});

test("computeDefinition returns null in body", async () => {
  const catalog = await makeCatalog();
  const offset = ROLE_DOC.indexOf("# Body");
  const result = computeDefinition(ROLE_DOC, offset, "skill-source/roles/deriver.md", catalog);
  assert.equal(result, null);
});
