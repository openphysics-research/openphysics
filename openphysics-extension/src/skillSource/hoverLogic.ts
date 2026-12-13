// Pure (no vscode) hover-content computation. Exercised by node:test;
// `hover.ts` thinly wraps this and produces a `vscode.Hover`.

import type { AuthoringCatalog } from "./catalog";
import { CatalogEntry, classifySkillSourcePath, describeField } from "./fieldMap";
import { OffsetRange, findListItemAtOffset } from "./frontmatter";

const TRUNCATE_LINES = 60;

export interface HoverPayload {
  /** Markdown body of the hover popover. */
  markdown: string;
  /** Range (byte offsets) of the value being hovered. */
  range: OffsetRange;
  /** The catalog entry resolved at the hover position; null when value is unresolved. */
  entry: CatalogEntry | null;
  /** True when the body was truncated. */
  truncated: boolean;
}

export interface HoverBodyProvider {
  /** Returns the long-form body for a fragment / skill block id, or null if unavailable. */
  bodyFor(entry: CatalogEntry): string | null;
}

export function computeHoverPayload(
  text: string,
  offset: number,
  sourceRelativePath: string,
  catalog: AuthoringCatalog,
  bodyProvider: HoverBodyProvider,
): HoverPayload | null {
  const classification = classifySkillSourcePath(sourceRelativePath);
  if (!classification) {
    return null;
  }
  const hit = findListItemAtOffset(text, offset);
  if (!hit) {
    return null;
  }
  const descriptor = describeField(classification, hit.fieldName);
  if (!descriptor || !descriptor.resolver) {
    return null;
  }
  const entries = descriptor.resolver(catalog);
  const entry = entries.find(e => e.id === hit.itemValue) ?? null;
  if (!entry) {
    return {
      markdown: `*Unresolved id:* \`${hit.itemValue}\``,
      range: hit.valueRange,
      entry: null,
      truncated: false,
    };
  }
  const body = bodyProvider.bodyFor(entry);
  const lines = (body ?? entry.summary ?? "").split("\n");
  const truncated = lines.length > TRUNCATE_LINES;
  const visible = truncated ? lines.slice(0, TRUNCATE_LINES) : lines;
  const parts: string[] = [];
  parts.push(`### ${entry.displayName}`);
  parts.push("");
  if (visible.length > 0) {
    parts.push(visible.join("\n").trimEnd());
  }
  if (truncated) {
    parts.push("");
    parts.push("*…(truncated, see source)*");
  }
  if (entry.sourcePath) {
    parts.push("");
    parts.push(`Source: \`${entry.sourcePath}\``);
  }
  return {
    markdown: parts.join("\n"),
    range: hit.valueRange,
    entry,
    truncated,
  };
}
