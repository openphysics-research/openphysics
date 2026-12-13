import test from "node:test";
import assert from "node:assert/strict";
import { BackendClient } from "../backendClient";
import { AuthoringCatalog } from "../skillSource/catalog";
import { computeHoverPayload, HoverBodyProvider } from "../skillSource/hoverLogic";
import type { CatalogEntry } from "../skillSource/fieldMap";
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

function makePayload(): SkillAuthoringCatalog {
  return {
    registry_revision: 1,
    fragments: [
      {
        kind: "startup_step",
        id: "startup_step.read_project_guidance",
        display_name: "Read project guidance",
        summary: "Short summary.",
        source_path: "skill-source/fragments/startup_step/read_project_guidance.md",
      },
    ],
    skill_blocks: [],
    tools: [{ id: "get_context", display_name: "get_context", summary: "Get node context." }],
    state_subscriptions: [],
    substitutions: [],
  };
}

async function makeCatalog(): Promise<AuthoringCatalog> {
  const payload = makePayload();
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async () => new Response(JSON.stringify(payload), { status: 200 }),
  });
  const catalog = new AuthoringCatalog(client);
  await catalog.refresh();
  return catalog;
}

const noBody: HoverBodyProvider = { bodyFor: () => null };

test("computeHoverPayload renders display_name + summary on a known fragment", async () => {
  const catalog = await makeCatalog();
  const offset = ROLE_DOC.indexOf("read_project_guidance");
  const result = computeHoverPayload(ROLE_DOC, offset, "skill-source/roles/deriver.md", catalog, noBody);
  assert.ok(result);
  assert.match(result.markdown, /### Read project guidance/);
  assert.match(result.markdown, /Short summary\./);
  assert.match(result.markdown, /Source:/);
});

test("computeHoverPayload truncates long bodies", async () => {
  const catalog = await makeCatalog();
  const longBody = Array.from({ length: 80 }, (_, i) => `line ${i + 1}`).join("\n");
  const provider: HoverBodyProvider = {
    bodyFor: (entry: CatalogEntry) =>
      entry.id === "startup_step.read_project_guidance" ? longBody : null,
  };
  const offset = ROLE_DOC.indexOf("read_project_guidance");
  const result = computeHoverPayload(ROLE_DOC, offset, "skill-source/roles/deriver.md", catalog, provider);
  assert.ok(result);
  assert.equal(result.truncated, true);
  assert.match(result.markdown, /truncated/);
  assert.match(result.markdown, /line 60/);
  assert.doesNotMatch(result.markdown, /line 70/);
});

test("computeHoverPayload returns null in body region", async () => {
  const catalog = await makeCatalog();
  const offset = ROLE_DOC.indexOf("# Body");
  const result = computeHoverPayload(ROLE_DOC, offset, "skill-source/roles/deriver.md", catalog, noBody);
  assert.equal(result, null);
});

test("computeHoverPayload reports unresolved id", async () => {
  const catalog = await makeCatalog();
  const docWithTypo = ROLE_DOC.replace("read_project_guidance", "read_project_guidnace");
  const offset = docWithTypo.indexOf("read_project_guidnace");
  const result = computeHoverPayload(docWithTypo, offset, "skill-source/roles/deriver.md", catalog, noBody);
  assert.ok(result);
  assert.equal(result.entry, null);
  assert.match(result.markdown, /Unresolved id/);
});
