/** Pure DTOs for adapting daemon skill diagnostics to an editor Problems view. */

export const SKILL_PROBLEM_SOURCE = "openphysics-skills";

export type SkillProblemSeverity = "error" | "warning";

export interface SkillProblemDiagnosticDto {
  readonly message: string;
  readonly severity: SkillProblemSeverity;
  readonly source: string;
  readonly code?: string;
}

export interface SkillProblemFileDto {
  readonly path: string;
  readonly diagnostics: SkillProblemDiagnosticDto[];
}

/**
 * Preserve the endpoint's source-validation-then-composition merge while
 * grouping diagnostics by file for a Problems collection adapter. Malformed
 * entries without a path are deliberately omitted; the remaining permissive
 * fallbacks match the extension's existing Problems behavior.
 */
export function mapSkillDiagnosticsToProblems(payload: unknown): SkillProblemFileDto[] {
  const record = asRecord(payload);
  const current = asRecord(record?.current);
  const entries = [
    ...recordArray(record?.source_validation),
    ...recordArray(current?.diagnostics),
  ];

  const grouped = new Map<string, SkillProblemDiagnosticDto[]>();
  for (const entry of entries) {
    const diagnosticPath = typeof entry.path === "string" ? entry.path : "";
    if (!diagnosticPath) {
      continue;
    }

    const diagnostic: SkillProblemDiagnosticDto = {
      message: typeof entry.message === "string" ? entry.message : "Skill diagnostic",
      severity: entry.severity === "warning" ? "warning" : "error",
      source: SKILL_PROBLEM_SOURCE,
      ...(typeof entry.code === "string" && entry.code ? { code: entry.code } : {}),
    };
    const forFile = grouped.get(diagnosticPath) ?? [];
    forFile.push(diagnostic);
    grouped.set(diagnosticPath, forFile);
  }

  return Array.from(grouped, ([diagnosticPath, diagnostics]) => ({
    path: diagnosticPath,
    diagnostics,
  }));
}

function asRecord(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : undefined;
}

function recordArray(value: unknown): Array<Record<string, unknown>> {
  return Array.isArray(value)
    ? value.flatMap(entry => {
      const record = asRecord(entry);
      return record ? [record] : [];
    })
    : [];
}
