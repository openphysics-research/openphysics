import { strict as assert } from "node:assert";
import { test } from "node:test";

import {
  GuidanceRole,
  engineTrim,
  readAudienceNames,
  readGuidanceTags,
} from "../guidanceAudience";

/** A catalogue in its order, the main agents' roles first. */
const ROLES: GuidanceRole[] = [
  { role_id: "orchestrator", display_name: "Orchestrator" },
  { role_id: "assistant", display_name: "Assistant" },
  { role_id: "calculator", display_name: "Calculator" },
  { role_id: "calculator-critic", display_name: "Calculator-Critic" },
  { role_id: "writer", display_name: "Writer" },
  { role_id: "reviewer", display_name: "Reviewer" },
];

const READINGS: Array<[string, unknown[], { labels: string[]; audience: string[]; noRole: string[] }]> = [
  ["only-main", ["only-main"], { labels: [], audience: ["main"], noRole: [] }],
  ["a tag in another letter case", ["Only-Main"], { labels: [], audience: ["main"], noRole: [] }],
  ["a padded tag", ["  only-writer\t"], { labels: [], audience: ["writer"], noRole: [] }],
  ["a repeat", ["only-writer", "ONLY-WRITER", " only-writer"], { labels: [], audience: ["writer"], noRole: [] }],
  ["a role id holding a dash, whole", ["only-calculator-critic"], { labels: [], audience: ["calculator-critic"], noRole: [] }],
  ["a tag naming no role", ["only-oldrole"], { labels: [], audience: ["oldrole"], noRole: ["oldrole"] }],
  ["the bare prefix", ["only-"], { labels: [], audience: [""], noRole: [""] }],
  ["a label holding only elsewhere", ["not-only-main", "only", "conventions only-main"], { labels: ["not-only-main", "only", "conventions only-main"], audience: [], noRole: [] }],
  ["labels in their order, as they stand", ["Notation", "conventions", "Notation"], { labels: ["Notation", "conventions", "Notation"], audience: [], noRole: [] }],
  ["the picker's order whatever the tags' order", ["only-oldrole", "only-reviewer", "only-zeta", "only-writer", "only-main"], {
    labels: [],
    audience: ["main", "writer", "reviewer", "oldrole", "zeta"],
    noRole: ["oldrole", "zeta"],
  }],
  ["a tag padded with U+0085, which the engine strips", ["\u0085only-writer\u0085"], { labels: [], audience: ["writer"], noRole: [] }],
  ["a tag padded with U+001F, which the engine strips", ["\u001fonly-writer\u001f"], { labels: [], audience: ["writer"], noRole: [] }],
  ["a tag padded with U+FEFF, which the engine keeps", ["\ufeffonly-writer"], { labels: ["\ufeffonly-writer"], audience: [], noRole: [] }],
  ["a label padded with U+FEFF at its end", ["notation\ufeff "], { labels: ["notation\ufeff"], audience: [], noRole: [] }],
  ["white space after the prefix, read whole", ["only- main", "only-writer "], { labels: [], audience: ["writer", " main"], noRole: [" main"] }],
];

/** A reading without the tags it held, as the table states it. */
function shape(reading: ReturnType<typeof readGuidanceTags>) {
  return { labels: reading.labels, audience: reading.audience, noRole: reading.noRole };
}

for (const [name, tags, expected] of READINGS) {
  test(`the reading of an entry's tags: ${name}`, () => {
    assert.deepEqual(shape(readGuidanceTags(tags, ROLES)), expected);
  });
}

test("with no catalogue every audience is read by its name and none is said to name no role", () => {
  assert.deepEqual(shape(readGuidanceTags(["only-oldrole", "only-writer", "only-main", "notation"])), {
    labels: ["notation"],
    audience: ["main", "oldrole", "writer"],
    noRole: [],
  });
});

test("a bare string is one tag", () => {
  assert.deepEqual(shape(readGuidanceTags("Only-Writer", ROLES)), { labels: [], audience: ["writer"], noRole: [] });
});

test("the reading holds, for each audience, the first tag that named it, trimmed", () => {
  const read = readGuidanceTags([" Only-OldRole ", "only-oldrole", "ONLY-WRITER"], ROLES);
  assert.deepEqual([...read.held], [["oldrole", "Only-OldRole"], ["writer", "ONLY-WRITER"]]);
});

test("the engine's trim takes its white space and no other", () => {
  assert.equal(engineTrim("\u0085\u001f\u001c\u3000 a b\t\n\u2028"), "a b");
  assert.equal(engineTrim("\ufeffa\u200b"), "\ufeffa\u200b");
});

test("ticked names are read in the picker's order, the names that are no role in the order the entry held them", () => {
  const held = readGuidanceTags(["only-zeta", "only-oldrole"], ROLES).audience;
  assert.deepEqual(readAudienceNames(["oldrole", "Writer", "zeta", "main", "writer"], held, ROLES), {
    audience: ["main", "writer", "zeta", "oldrole"],
    noRole: ["zeta", "oldrole"],
  });
  assert.deepEqual(readAudienceNames(["oldrole", "writer"], [], undefined), { audience: ["oldrole", "writer"], noRole: [] });
  assert.deepEqual(readAudienceNames([], held, ROLES), { audience: [], noRole: [] });
});
