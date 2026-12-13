import { strict as assert } from "node:assert";
import { describe, it } from "node:test";

import { humanizeLabel } from "../labels";

describe("humanizeLabel", () => {
  it("converts underscored canonical labels to readable form", () => {
    assert.equal(humanizeLabel("LEMMA_MY_LEMMA_42"), "Lemma my lemma 42");
    assert.equal(humanizeLabel("THM_BANACH_SPACE"), "Thm banach space");
  });

  it("handles single-word labels", () => {
    assert.equal(humanizeLabel("ROOT"), "Root");
  });

  it("returns empty string for nullish or whitespace input", () => {
    assert.equal(humanizeLabel(undefined), "");
    assert.equal(humanizeLabel(null), "");
    assert.equal(humanizeLabel(""), "");
    assert.equal(humanizeLabel("   "), "");
  });

  it("preserves colons and digits in the canonical handle", () => {
    assert.equal(humanizeLabel("draft:abc123"), "Draft:abc123");
  });

  it("trims surrounding whitespace", () => {
    assert.equal(humanizeLabel("  ROOT_NODE  "), "Root node");
  });
});
