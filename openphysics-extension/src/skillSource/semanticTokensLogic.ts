import { classifySkillSourcePath } from "./fieldMap";
import { OffsetRange, parseFrontmatter } from "./frontmatter";

export type SkillSourceSemanticTokenType = "operator" | "variable";

export interface SkillSourceSemanticToken {
  range: OffsetRange;
  tokenType: SkillSourceSemanticTokenType;
}

const SUBSTITUTION_RE = /\{\{\s*([A-Za-z_][A-Za-z0-9_:]*)\s*\}\}/g;

export function computeSubstitutionSemanticTokens(
  text: string,
  sourceRelativePath: string,
): SkillSourceSemanticToken[] {
  if (!classifySkillSourcePath(sourceRelativePath)) {
    return [];
  }
  const parsed = parseFrontmatter(text);
  const bodyStart = parsed.bodyRange.start;
  const body = text.slice(bodyStart, parsed.bodyRange.end);
  const tokens: SkillSourceSemanticToken[] = [];

  SUBSTITUTION_RE.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = SUBSTITUTION_RE.exec(body)) !== null) {
    const full = match[0];
    const token = match[1];
    const fullStart = bodyStart + match.index;
    const tokenInMatch = full.indexOf(token);
    const closeInMatch = full.lastIndexOf("}}");
    if (tokenInMatch === -1 || closeInMatch === -1) {
      continue;
    }
    tokens.push({
      range: { start: fullStart, end: fullStart + 2 },
      tokenType: "operator",
    });
    tokens.push({
      range: {
        start: fullStart + tokenInMatch,
        end: fullStart + tokenInMatch + token.length,
      },
      tokenType: "variable",
    });
    tokens.push({
      range: { start: fullStart + closeInMatch, end: fullStart + closeInMatch + 2 },
      tokenType: "operator",
    });
  }

  return tokens;
}
