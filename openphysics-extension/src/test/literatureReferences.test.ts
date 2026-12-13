import assert from "node:assert/strict";
import { test } from "node:test";
import { resolveLiteratureReference } from "../literatureReferences";

const keys = new Set(["Sahoo:2018lxl", "1808.03288", "10.1000/example"]);

test("literature links use exact catalog keys, including colons, arXiv IDs and DOIs", () => {
  for (const paperKey of keys) assert.deepEqual(resolveLiteratureReference(paperKey, keys), { paperKey });
  for (const target of ["sahoo:2018lxl", "Sahoo:2018lxl-extra", "MISSING", "https://example.org"]) {
    assert.equal(resolveLiteratureReference(target, keys), null);
  }
});

test("source citations preserve file, line range and colon-containing equation labels", () => {
  assert.deepEqual(resolveLiteratureReference("Sahoo:2018lxl:sections/main.tex:120-125:eq:2:3", keys), {
    paperKey: "Sahoo:2018lxl", file: "sections/main.tex", line: 120, endLine: 125, equation: "eq:2:3",
  });
  for (const suffix of ["main.tex:0", "main.tex:5-3", "main.tex:x", "main.tex:99999999999999999999"]) {
    assert.equal(resolveLiteratureReference("Sahoo:2018lxl:" + suffix, keys), null);
  }
});

test("a reference that reads two ways takes the shortest registered key first", () => {
  const target = "Lee:2020ab:main.tex:12:5";
  assert.deepEqual(resolveLiteratureReference(target, new Set(["Lee:2020ab", "Lee:2020ab:main.tex"])), {
    paperKey: "Lee:2020ab", file: "main.tex", line: 12, endLine: 12, equation: "5",
  });
  assert.deepEqual(resolveLiteratureReference(target, new Set(["Lee:2020ab:main.tex"])), {
    paperKey: "Lee:2020ab:main.tex", file: "12", line: 5, endLine: 5, equation: undefined,
  });
});

test("a reference with no label, or an empty one, links to no equation", () => {
  for (const target of ["Sahoo:2018lxl:main.tex:12", "Sahoo:2018lxl:main.tex:12:"]) {
    const link = resolveLiteratureReference(target, keys);
    assert.ok(link);
    assert.equal(link.equation, undefined);
  }
});

test("a registered key is looked for among a reference's first eight readings only", () => {
  // `K:f:1:2:3:4:5:6:7:8:9`: the n-th reading's line is the field `n`.
  const target = "K:f:1:2:3:4:5:6:7:8:9";
  assert.deepEqual(resolveLiteratureReference(target, new Set(["K:f:1:2:3:4:5:6"])), {
    paperKey: "K:f:1:2:3:4:5:6", file: "7", line: 8, endLine: 8, equation: "9",
  });
  assert.equal(resolveLiteratureReference(target, new Set(["K:f:1:2:3:4:5:6:7"])), null);
});

test("a reference with a line break links nowhere", () => {
  for (const target of ["Sahoo:2018lxl:main\n.tex:12:5", "Sahoo:2018lxl:main.tex:12:eq\r1"]) {
    assert.equal(resolveLiteratureReference(target, keys), null);
  }
});
