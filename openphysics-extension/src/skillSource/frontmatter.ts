// Pure (no vscode) frontmatter parser used by the skill-source language
// providers and the diagnostics pipeline. The vscode bindings convert
// `OffsetRange` values to `vscode.Range` via `doc.positionAt`.

import * as YAML from "yaml";

export interface OffsetRange {
  start: number;
  end: number;
}

export interface FrontmatterParse {
  /** Parsed YAML document, or null on parse error / missing frontmatter. */
  document: YAML.Document.Parsed | null;
  /** Range (byte offsets) of the frontmatter block including the `---` fences. */
  frontmatterRange: OffsetRange | null;
  /** Range (byte offsets) of the markdown body (everything after the closing `---`). */
  bodyRange: OffsetRange;
  /**
   * Byte offset (in the source text) where the YAML block starts — i.e.
   * the offset right after the opening `---\n` (or `---\r\n`) fence. Used
   * to translate YAML node ranges (which are relative to the YAML block)
   * into file offsets.
   */
  yamlBlockStart: number;
  /** YAML parse error message, or null. */
  parseError: string | null;
}

const FRONTMATTER_RE = /^---\r?\n([\s\S]*?)\r?\n---\r?\n?/;

export function parseFrontmatter(text: string): FrontmatterParse {
  const match = FRONTMATTER_RE.exec(text);
  if (!match) {
    return {
      document: null,
      frontmatterRange: null,
      bodyRange: { start: 0, end: text.length },
      yamlBlockStart: 0,
      parseError: null,
    };
  }
  const fenceEnd = match.index + match[0].length;
  // The opening fence is "---" plus a single newline ("\n" or "\r\n"); the
  // YAML body starts right after that newline.
  const firstNewline = match[0].indexOf("\n");
  const yamlBlockStart = match.index + firstNewline + 1;
  const yamlText = match[1];
  let doc: YAML.Document.Parsed | null = null;
  let parseError: string | null = null;
  try {
    doc = YAML.parseDocument(yamlText, { keepSourceTokens: true });
    if (doc.errors.length > 0) {
      parseError = doc.errors[0].message;
    }
  } catch (err) {
    parseError = err instanceof Error ? err.message : String(err);
  }
  return {
    document: doc,
    frontmatterRange: { start: match.index, end: fenceEnd },
    bodyRange: { start: fenceEnd, end: text.length },
    yamlBlockStart,
    parseError,
  };
}

export interface ListItemHit {
  /** Top-level frontmatter field name (e.g. "startup_contract"). */
  fieldName: string;
  /** The literal scalar value at the cursor (string form). */
  itemValue: string;
  /** Range (byte offsets in the source text) covering just the scalar value. */
  valueRange: OffsetRange;
}

/**
 * Locate the list-item scalar at `offset` inside the parsed frontmatter.
 *
 * Returns null if:
 * - `offset` is outside the frontmatter,
 * - the frontmatter root is not a YAML map,
 * - the field at `offset` is not a sequence (e.g. cursor is on a scalar
 *   value or on a key), or
 * - the cursor is not on a sequence item scalar.
 */
export function findListItemAtOffset(
  text: string,
  offset: number,
): ListItemHit | null {
  const parsed = parseFrontmatter(text);
  if (!parsed.document || !parsed.frontmatterRange) {
    return null;
  }
  if (offset < parsed.frontmatterRange.start || offset > parsed.frontmatterRange.end) {
    return null;
  }
  const yamlBlockStart = parsed.yamlBlockStart;
  const yamlOffset = offset - yamlBlockStart;
  const root = parsed.document.contents;
  if (!root || !YAML.isMap(root)) {
    return null;
  }
  for (const pair of root.items) {
    if (!YAML.isScalar(pair.key)) {
      continue;
    }
    const fieldName = String(pair.key.value);
    const value = pair.value;
    if (!value || !YAML.isSeq(value)) {
      continue;
    }
    for (const item of value.items) {
      if (!YAML.isScalar(item)) {
        continue;
      }
      const range = item.range;
      if (!range) {
        continue;
      }
      const [start, valueEnd /*, nodeEnd */] = range;
      if (yamlOffset >= start && yamlOffset <= valueEnd) {
        return {
          fieldName,
          itemValue: String(item.value),
          valueRange: {
            start: start + yamlBlockStart,
            end: valueEnd + yamlBlockStart,
          },
        };
      }
    }
  }
  return null;
}

/**
 * Completion needs a useful field context even before a scalar item exists,
 * e.g. `startup_contract: [|]` or an empty block item `  - |`.
 */
export function findListCompletionContextAtOffset(
  text: string,
  offset: number,
): ListItemHit | null {
  const scalarHit = findListItemAtOffset(text, offset);
  if (scalarHit) {
    return scalarHit;
  }
  const parsed = parseFrontmatter(text);
  if (!parsed.frontmatterRange) {
    return null;
  }
  if (offset < parsed.frontmatterRange.start || offset > parsed.frontmatterRange.end) {
    return null;
  }

  const lineStart = text.lastIndexOf("\n", Math.max(0, offset - 1)) + 1;
  const nextNewline = text.indexOf("\n", offset);
  const lineEnd = nextNewline === -1 ? text.length : nextNewline;
  const line = text.slice(lineStart, lineEnd);
  const offsetInLine = offset - lineStart;

  const flowMatch = /^(\s*)([A-Za-z_][A-Za-z0-9_]*):\s*\[/.exec(line);
  if (flowMatch) {
    const openIndex = line.indexOf("[", flowMatch[0].length - 1);
    const closeIndex = line.indexOf("]", openIndex + 1);
    if (
      openIndex !== -1 &&
      offsetInLine > openIndex &&
      (closeIndex === -1 || offsetInLine <= closeIndex)
    ) {
      return {
        fieldName: flowMatch[2],
        itemValue: "",
        valueRange: { start: offset, end: offset },
      };
    }
  }

  if (/^\s*-\s*$/.test(line) && offsetInLine >= line.indexOf("-") + 1) {
    const fieldName = findNearestSequenceField(text, parsed.frontmatterRange.start, lineStart);
    if (fieldName) {
      return {
        fieldName,
        itemValue: "",
        valueRange: { start: offset, end: offset },
      };
    }
  }
  return null;
}

function findNearestSequenceField(text: string, frontmatterStart: number, beforeOffset: number): string | null {
  const prefix = text.slice(frontmatterStart, beforeOffset);
  const lines = prefix.split(/\r?\n/);
  for (let index = lines.length - 1; index >= 0; index -= 1) {
    const line = lines[index];
    const match = /^([A-Za-z_][A-Za-z0-9_]*):\s*$/.exec(line);
    if (match) {
      return match[1];
    }
  }
  return null;
}

/**
 * List every list-item scalar under each top-level sequence field. Used by
 * diagnostics (catalog-lookup pass) and by the "duplicate within list" check.
 */
export interface ListItemEntry {
  fieldName: string;
  itemValue: string;
  valueRange: OffsetRange;
}

export function listSequenceItems(text: string): ListItemEntry[] {
  const parsed = parseFrontmatter(text);
  if (!parsed.document) {
    return [];
  }
  const yamlBlockStart = parsed.yamlBlockStart;
  const root = parsed.document.contents;
  if (!root || !YAML.isMap(root)) {
    return [];
  }
  const out: ListItemEntry[] = [];
  for (const pair of root.items) {
    if (!YAML.isScalar(pair.key)) {
      continue;
    }
    const fieldName = String(pair.key.value);
    const value = pair.value;
    if (!value || !YAML.isSeq(value)) {
      continue;
    }
    for (const item of value.items) {
      if (!YAML.isScalar(item) || item.range == null) {
        continue;
      }
      const [start, valueEnd] = item.range;
      out.push({
        fieldName,
        itemValue: String(item.value),
        valueRange: {
          start: start + yamlBlockStart,
          end: valueEnd + yamlBlockStart,
        },
      });
    }
  }
  return out;
}
