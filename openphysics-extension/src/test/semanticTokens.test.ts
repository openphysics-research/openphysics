import test from "node:test";
import assert from "node:assert/strict";
import { computeSubstitutionSemanticTokens } from "../skillSource/semanticTokensLogic";

const DOC = `---
role_id: deriver
display_name: "{{capabilities}}"
startup_contract: []
---

# Body
Use {{capabilities}} and {{ mathematica:libraries }}.
`;

test("computeSubstitutionSemanticTokens highlights substitution braces and contents in body", () => {
  const tokens = computeSubstitutionSemanticTokens(
    DOC,
    "skill-source/roles/deriver.md",
  );
  assert.deepEqual(
    tokens.map(token => [DOC.slice(token.range.start, token.range.end), token.tokenType]),
    [
      ["{{", "operator"],
      ["capabilities", "variable"],
      ["}}", "operator"],
      ["{{", "operator"],
      ["mathematica:libraries", "variable"],
      ["}}", "operator"],
    ],
  );
});

test("computeSubstitutionSemanticTokens ignores non-skill-source paths", () => {
  assert.deepEqual(computeSubstitutionSemanticTokens(DOC, "README.md"), []);
});
