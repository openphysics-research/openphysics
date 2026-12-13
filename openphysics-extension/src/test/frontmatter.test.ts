import test from "node:test";
import assert from "node:assert/strict";
import {
  findListItemAtOffset,
  listSequenceItems,
  parseFrontmatter,
} from "../skillSource/frontmatter";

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
Some prose.
`;

test("parseFrontmatter extracts the frontmatter and body ranges", () => {
  const parsed = parseFrontmatter(ROLE_DOC);
  assert.ok(parsed.frontmatterRange);
  assert.ok(parsed.document);
  assert.equal(parsed.parseError, null);
  assert.equal(ROLE_DOC.slice(parsed.bodyRange.start, parsed.bodyRange.end).trim().startsWith("# Body"), true);
});

test("findListItemAtOffset returns the hit on a sequence item scalar", () => {
  const target = "startup_step.call_get_startup_brief";
  const offset = ROLE_DOC.indexOf(target) + 5;
  const hit = findListItemAtOffset(ROLE_DOC, offset);
  assert.ok(hit);
  assert.equal(hit.fieldName, "startup_contract");
  assert.equal(hit.itemValue, target);
  assert.equal(ROLE_DOC.slice(hit.valueRange.start, hit.valueRange.end), target);
});

test("findListItemAtOffset distinguishes between fields", () => {
  const target = "search_graph";
  const offset = ROLE_DOC.indexOf(target) + 1;
  const hit = findListItemAtOffset(ROLE_DOC, offset);
  assert.ok(hit);
  assert.equal(hit.fieldName, "primary_tools");
  assert.equal(hit.itemValue, target);
});

test("findListItemAtOffset returns null inside the body", () => {
  const offset = ROLE_DOC.indexOf("Some prose");
  const hit = findListItemAtOffset(ROLE_DOC, offset);
  assert.equal(hit, null);
});

test("findListItemAtOffset returns null on a scalar (non-sequence) field key", () => {
  const offset = ROLE_DOC.indexOf("display_name") + 2;
  const hit = findListItemAtOffset(ROLE_DOC, offset);
  assert.equal(hit, null);
});

test("parseFrontmatter handles missing frontmatter gracefully", () => {
  const parsed = parseFrontmatter("# Just a body\n");
  assert.equal(parsed.document, null);
  assert.equal(parsed.frontmatterRange, null);
});

test("parseFrontmatter records YAML errors", () => {
  const broken = "---\nfoo: [unterminated\n---\nbody\n";
  const parsed = parseFrontmatter(broken);
  assert.notEqual(parsed.parseError, null);
});

test("findListItemAtOffset works with CRLF line endings", () => {
  const crlf = ROLE_DOC.replace(/\n/g, "\r\n");
  const target = "startup_step.read_project_guidance";
  const offset = crlf.indexOf(target) + 5;
  const hit = findListItemAtOffset(crlf, offset);
  assert.ok(hit, "expected a hit on CRLF document");
  assert.equal(hit.fieldName, "startup_contract");
  assert.equal(hit.itemValue, target);
  // Critically: the value range must point to the actual scalar in the
  // CRLF source, not to a position offset by the missing \r byte.
  assert.equal(crlf.slice(hit.valueRange.start, hit.valueRange.end), target);
});

test("listSequenceItems returns every list scalar", () => {
  const items = listSequenceItems(ROLE_DOC);
  const fields = new Set(items.map(item => item.fieldName));
  assert.equal(fields.has("startup_contract"), true);
  assert.equal(fields.has("primary_tools"), true);
  const startup = items.filter(i => i.fieldName === "startup_contract").map(i => i.itemValue);
  assert.deepEqual(startup.sort(), [
    "startup_step.call_get_startup_brief",
    "startup_step.read_project_guidance",
  ]);
});
