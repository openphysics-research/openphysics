import test from "node:test";
import assert from "node:assert/strict";
import { BackendClient } from "../backendClient";
import { AuthoringCatalog } from "../skillSource/catalog";
import type { SkillAuthoringCatalog } from "../types";

function makeCatalog(revision: number, extraTool = "get_context"): SkillAuthoringCatalog {
  return {
    registry_revision: revision,
    fragments: [
      {
        kind: "startup_step",
        id: "startup_step.read_project_guidance",
        display_name: "Read project guidance",
        summary: "Read guidance",
        source_path: "skill-source/fragments/startup_step/read_project_guidance.md",
      },
    ],
    skill_blocks: [
      {
        kind: "role",
        id: "deriver",
        display_name: "Deriver",
        summary: "Derive lemmas",
        source_path: "skill-source/roles/deriver.md",
      },
    ],
    tools: [{ id: extraTool, display_name: extraTool, summary: "" }],
    state_subscriptions: [],
    substitutions: [
      { token: "capabilities", summary: "Caps", owning_capability: null },
    ],
  };
}

function makeClient(payloads: Array<SkillAuthoringCatalog | Error>): BackendClient {
  let i = 0;
  return new BackendClient("http://openphysics.test", {
    fetchImpl: async () => {
      const next = payloads[Math.min(i, payloads.length - 1)];
      i += 1;
      if (next instanceof Error) {
        throw next;
      }
      return new Response(JSON.stringify(next), { status: 200 });
    },
  });
}

test("AuthoringCatalog populates on refresh and exposes lookups", async () => {
  const client = makeClient([makeCatalog(1)]);
  const catalog = new AuthoringCatalog(client);
  assert.equal(catalog.status, "empty");
  await catalog.refresh();
  assert.equal(catalog.status, "fresh");
  assert.equal(catalog.revision, 1);
  assert.equal(catalog.fragmentById("startup_step.read_project_guidance")?.display_name, "Read project guidance");
  assert.equal(catalog.skillBlocksByKind("role").length, 1);
  assert.equal(catalog.toolById("get_context")?.id, "get_context");
});

test("AuthoringCatalog flips to unreachable on fetch error and preserves cache", async () => {
  const client = makeClient([makeCatalog(1), new Error("boom")]);
  const catalog = new AuthoringCatalog(client);
  await catalog.refresh();
  assert.equal(catalog.status, "fresh");
  await catalog.refresh();
  assert.equal(catalog.status, "unreachable");
  assert.equal(catalog.revision, 1);
  assert.equal(catalog.fragmentById("startup_step.read_project_guidance")?.id, "startup_step.read_project_guidance");
});

test("AuthoringCatalog ignores out-of-order revisions", async () => {
  const client = makeClient([makeCatalog(5), makeCatalog(2, "search_graph")]);
  const catalog = new AuthoringCatalog(client);
  await catalog.refresh();
  assert.equal(catalog.revision, 5);
  await catalog.refresh();
  // Cache should still hold revision 5 (the lower revision is rejected).
  assert.equal(catalog.revision, 5);
  assert.equal(catalog.toolById("get_context")?.id, "get_context");
});

test("AuthoringCatalog notifies onDidChange listeners on status flip", async () => {
  const client = makeClient([makeCatalog(1)]);
  const catalog = new AuthoringCatalog(client);
  const events: string[] = [];
  catalog.onDidChange(event => events.push(event.status));
  await catalog.refresh();
  assert.deepEqual(events, ["fresh"]);
});

test("AuthoringCatalog notifies onDidChange listeners on revision change", async () => {
  const client = makeClient([makeCatalog(1), makeCatalog(2, "search_graph")]);
  const catalog = new AuthoringCatalog(client);
  const events: Array<{ status: string; revision: number }> = [];
  catalog.onDidChange(event => events.push({ status: event.status, revision: catalog.revision }));

  await catalog.refresh();
  await catalog.refresh();

  assert.deepEqual(events, [
    { status: "fresh", revision: 1 },
    { status: "fresh", revision: 2 },
  ]);
  assert.equal(catalog.toolById("search_graph")?.id, "search_graph");
});
