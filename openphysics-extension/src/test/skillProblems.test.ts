import test from "node:test";
import assert from "node:assert/strict";
import {
  mapSkillDiagnosticsToProblems,
  SKILL_PROBLEM_SOURCE,
} from "../skillProblems";

test("Problems DTO preserves the endpoint merge and groups diagnostics by path", () => {
  const mapped = mapSkillDiagnosticsToProblems({
    source_validation: [
      {
        path: "/workspace/skill-source/roles/a.md",
        message: "source error",
        severity: "error",
        code: "source_code",
      },
      {
        path: "/workspace/skill-source/roles/b.md",
        message: "source warning",
        severity: "warning",
        code: "warning_code",
      },
    ],
    current: {
      diagnostics: [
        {
          path: "/workspace/skill-source/roles/a.md",
          message: "composition warning",
          severity: "warning",
          code: "composition_code",
        },
      ],
    },
  });

  assert.deepEqual(mapped, [
    {
      path: "/workspace/skill-source/roles/a.md",
      diagnostics: [
        {
          message: "source error",
          severity: "error",
          source: SKILL_PROBLEM_SOURCE,
          code: "source_code",
        },
        {
          message: "composition warning",
          severity: "warning",
          source: SKILL_PROBLEM_SOURCE,
          code: "composition_code",
        },
      ],
    },
    {
      path: "/workspace/skill-source/roles/b.md",
      diagnostics: [
        {
          message: "source warning",
          severity: "warning",
          source: SKILL_PROBLEM_SOURCE,
          code: "warning_code",
        },
      ],
    },
  ]);
});

test("Problems DTO omits pathless entries and applies safe field defaults", () => {
  const mapped = mapSkillDiagnosticsToProblems({
    source_validation: [
      null,
      "not a diagnostic",
      { message: "missing path", code: "ignored" },
      { path: "", message: "empty path" },
      { path: "/workspace/a.md", message: 42, severity: "information", code: 7 },
    ],
    current: {
      diagnostics: [
        { path: "/workspace/a.md", message: "", severity: "warning", code: "" },
      ],
    },
  });

  assert.deepEqual(mapped, [
    {
      path: "/workspace/a.md",
      diagnostics: [
        {
          message: "Skill diagnostic",
          severity: "error",
          source: "openphysics-skills",
        },
        {
          message: "",
          severity: "warning",
          source: "openphysics-skills",
        },
      ],
    },
  ]);
});

test("Problems mapping tolerates absent or malformed endpoint sections", () => {
  assert.deepEqual(mapSkillDiagnosticsToProblems(undefined), []);
  assert.deepEqual(mapSkillDiagnosticsToProblems([]), []);
  assert.deepEqual(mapSkillDiagnosticsToProblems({ source_validation: {}, current: [] }), []);
});
