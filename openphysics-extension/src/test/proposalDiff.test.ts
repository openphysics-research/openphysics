import { strict as assert } from "node:assert";
import { test } from "node:test";
import { diffTextBlocks } from "../proposalDiff";

test("both source texts survive a proposal diff, including math, fences, and trailing newlines", () => {
  const samples = [
    "", "plain text", "plain\r\ntext\r\n", "prefix $a\n+ b$ suffix\n",
    "prefix $a\n+ c$ suffix\n", "$$\nx = 1\n$$\n", "\\[x = 2\\]\n",
    "intro\n```\nx = $5 + $9\n```\nend\n", "intro\n```\nx = 6\n```\nend\n",
    "**mass** and *charge*", "**masses** and `x=16`", "α 😀\nβ 😃\n",
  ];
  for (const before of samples) {
    for (const after of samples) {
      const blocks = diffTextBlocks(before, after);
      assert.equal(blocks.filter((block) => block.kind !== "add").map((block) => block.text).join("\n"),
        before.replace(/\r\n/g, "\n"));
      assert.equal(blocks.filter((block) => block.kind !== "del").map((block) => block.text).join("\n"),
        after.replace(/\r\n/g, "\n"));
    }
  }
});

test("a large unbroken replacement retains a complete review when fine alignment exceeds its budget", () => {
  const before = "x".repeat(5000);
  const after = "y".repeat(5000);
  const blocks = diffTextBlocks(before, after);
  assert.deepEqual(blocks.map((block) => [block.kind, block.text]), [["del", before], ["add", after]]);
  assert.deepEqual(blocks.map((block) => block.fragments![0].changes),
    [[{ start: 0, end: before.length }], [{ start: 0, end: after.length }]]);
});
