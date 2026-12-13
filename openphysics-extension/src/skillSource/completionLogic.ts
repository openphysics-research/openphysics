// Pure (no vscode) completion-payload computation. Exercised by node:test;
// the vscode binding in `completion.ts` thinly wraps this.

import type { AuthoringCatalog } from "./catalog";
import { CatalogEntry, classifySkillSourcePath, describeField } from "./fieldMap";
import { OffsetRange, findListCompletionContextAtOffset, parseFrontmatter } from "./frontmatter";

export type CompletionEntryKind = "reference" | "substitution";

export interface CompletionPayloadEntry extends CatalogEntry {
  kind: CompletionEntryKind;
  insertText?: string;
  filterText?: string;
}

export interface CompletionPayload {
  entries: CompletionPayloadEntry[];
  /** Range (byte offsets) covering the scalar value to be replaced. */
  range: OffsetRange;
}

export function computeCompletionPayload(
  text: string,
  offset: number,
  sourceRelativePath: string,
  catalog: AuthoringCatalog,
): CompletionPayload | null {
  const classification = classifySkillSourcePath(sourceRelativePath);
  if (!classification) {
    return null;
  }
  const substitutionHit = findSubstitutionCompletionContextAtOffset(text, offset);
  if (substitutionHit) {
    return {
      entries: catalog.substitutions().map(row => ({
        id: `{{${row.token}}}`,
        displayName: row.owning_capability
          ? `Substitution from ${row.owning_capability}`
          : "Built-in substitution",
        summary: row.summary,
        kind: "substitution",
        insertText: `${row.token}${substitutionHit.hasClosingBraces ? "" : "}}"}`,
        filterText: row.token,
      })),
      range: substitutionHit.valueRange,
    };
  }
  const hit = findListCompletionContextAtOffset(text, offset);
  if (!hit) {
    return null;
  }
  const descriptor = describeField(classification, hit.fieldName);
  if (!descriptor || !descriptor.resolver) {
    return null;
  }
  return {
    entries: descriptor.resolver(catalog).map(entry => ({ ...entry, kind: "reference" })),
    range: hit.valueRange,
  };
}

interface SubstitutionCompletionHit {
  valueRange: OffsetRange;
  hasClosingBraces: boolean;
}

const PARTIAL_SUBSTITUTION_RE = /^(\s*)([A-Za-z_][A-Za-z0-9_:]*)?$/;
const SUBSTITUTION_TOKEN_CHAR_RE = /[A-Za-z0-9_:]/;

function findSubstitutionCompletionContextAtOffset(
  text: string,
  offset: number,
): SubstitutionCompletionHit | null {
  const parsed = parseFrontmatter(text);
  if (offset < parsed.bodyRange.start || offset > parsed.bodyRange.end) {
    return null;
  }
  const prefix = text.slice(parsed.bodyRange.start, offset);
  const openRelative = prefix.lastIndexOf("{{");
  if (openRelative === -1) {
    return null;
  }
  const openStart = parsed.bodyRange.start + openRelative;
  const beforeCursor = text.slice(openStart + 2, offset);
  if (beforeCursor.includes("}}") || beforeCursor.includes("\n") || beforeCursor.includes("\r")) {
    return null;
  }
  const match = PARTIAL_SUBSTITUTION_RE.exec(beforeCursor);
  if (!match) {
    return null;
  }
  const tokenStart = openStart + 2 + match[1].length;
  const lineEnd = nextLineEnd(text, offset);
  const closeStart = text.indexOf("}}", offset);
  if (closeStart !== -1 && closeStart <= lineEnd) {
    return {
      valueRange: { start: tokenStart, end: closeStart },
      hasClosingBraces: true,
    };
  }
  let tokenEnd = offset;
  while (tokenEnd < lineEnd && SUBSTITUTION_TOKEN_CHAR_RE.test(text[tokenEnd])) {
    tokenEnd += 1;
  }
  return {
    valueRange: { start: tokenStart, end: tokenEnd },
    hasClosingBraces: false,
  };
}

function nextLineEnd(text: string, offset: number): number {
  const newline = text.indexOf("\n", offset);
  return newline === -1 ? text.length : newline;
}
