/** Proposal-only diff computation and source-aware rendering annotations. */
import { diffArrays, diffChars } from "diff";
import { mathAt, splitFences, splitInlineMarkdown } from "./webview/graph/tex";

export type DiffLineKind = "context" | "del" | "add";

export interface DiffLine {
  kind: DiffLineKind;
  text: string;
}

/**
 * Line-based diff of two texts: the longest common subsequence of their lines
 * is the context, everything dropped from `before` is a `del`, everything new
 * in `after` is an `add`. Deletions for a region precede its insertions, which
 * is what makes the result read as a patch.
 *
 * The DP table is |before| × |after|; node statements are the input, so the
 * quadratic term is over a handful of hundreds of lines at worst.
 */
export function diffLines(before: string, after: string): DiffLine[] {
  return diffLineArrays(splitLines(before), splitLines(after));
}

function diffLineArrays(left: string[], right: string[]): DiffLine[] {
  // lcs[i][j] = length of the longest common subsequence of left[i..], right[j..]
  const lcs: number[][] = Array.from({ length: left.length + 1 }, () =>
    new Array<number>(right.length + 1).fill(0),
  );
  for (let i = left.length - 1; i >= 0; i--) {
    for (let j = right.length - 1; j >= 0; j--) {
      lcs[i][j] = left[i] === right[j]
        ? lcs[i + 1][j + 1] + 1
        : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
    }
  }
  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < left.length && j < right.length) {
    if (left[i] === right[j]) {
      out.push({ kind: "context", text: left[i] });
      i += 1;
      j += 1;
    } else if (lcs[i + 1][j] >= lcs[i][j + 1]) {
      out.push({ kind: "del", text: left[i] });
      i += 1;
    } else {
      out.push({ kind: "add", text: right[j] });
      j += 1;
    }
  }
  for (; i < left.length; i++) out.push({ kind: "del", text: left[i] });
  for (; j < right.length; j++) out.push({ kind: "add", text: right[j] });
  return out;
}

/** An empty text is zero lines, not one blank one — otherwise a pure insert
 *  reads as a replacement of a line that was never there. */
function splitLines(value: string): string[] {
  return value.length === 0 ? [] : value.split(/\r?\n/);
}

/** Consecutive diff lines of one kind, joined by newlines. Text proposals also
 * carry rendering fragments with inline change ranges. */
export interface DiffBlock {
  kind: DiffLineKind;
  text: string;
  fragments?: DiffFragment[];
}

export function groupDiffBlocks(lines: readonly DiffLine[]): DiffBlock[] {
  const blocks: DiffBlock[] = [];
  for (const line of lines) {
    const last = blocks[blocks.length - 1];
    if (last && last.kind === line.kind) {
      last.text += `\n${line.text}`;
    } else {
      blocks.push({ kind: line.kind, text: line.text });
    }
  }
  return blocks;
}

interface ChangeRange { start: number; end: number }
type FragmentKind = "text" | "bold" | "italic" | "code" | "math" | "fence";

/** Text is literal for prose/Markdown; math and fences retain their source so
 * the existing renderer can typeset them intact. Offsets use UTF-16, like slice. */
export interface DiffFragment {
  kind: FragmentKind;
  text: string;
  changes: ChangeRange[];
  display?: boolean;
}

interface SourcePart {
  kind: FragmentKind;
  source: string;
  text: string;
  start: number;
  contentStart: number;
  display?: boolean;
}

function atomic(part: SourcePart): boolean {
  return part.kind === "math" || part.kind === "fence";
}

/** Reuse the shipped lexer, retaining source offsets rather than reparsing
 * annotated fragments. In particular, highlighting never cuts a delimiter. */
function sourceParts(text: string): SourcePart[] {
  const parts: SourcePart[] = [];
  function plain(source: string, start: number): void {
    for (const span of splitInlineMarkdown(source)) {
      const marker = span.kind === "bold" ? 2 : span.kind === "text" ? 0 : 1;
      const length = span.value.length + marker * 2;
      parts.push({ kind: span.kind, source: source.slice(0, length), text: span.value,
        start, contentStart: start + marker });
      source = source.slice(length);
      start += length;
    }
  }
  for (const chunk of splitFences(text, false)) {
    if (chunk.kind === "code") {
      const source = text.slice(chunk.start, chunk.end);
      parts.push({ kind: "fence", source, text: source, start: chunk.start, contentStart: chunk.start });
      continue;
    }
    let from = 0;
    let i = 0;
    while (i < chunk.value.length) {
      const math = mathAt(chunk.value, i);
      if (math) {
        plain(chunk.value.slice(from, i), chunk.start + from);
        const source = chunk.value.slice(i, math.end);
        parts.push({ kind: "math", source, text: source,
          start: chunk.start + i, contentStart: chunk.start + i, display: math.display });
        i = math.end;
        from = i;
      } else {
        // Match the shared lexer's treatment of an unmatched opener: its
        // remaining text stays literal, including any later delimiters.
        if (chunk.value[i] === "$" || chunk.value.startsWith("\\(", i) || chunk.value.startsWith("\\[", i)) break;
        i += chunk.value[i] === "\\" ? 2 : 1;
      }
    }
    plain(chunk.value.slice(from), chunk.start + from);
  }
  return parts;
}

/** Physical lines, except a complete equation or fence cannot be cut in two. */
function reviewLines(text: string): string[] {
  if (!text) return [];
  const protectedParts = sourceParts(text).filter(atomic);
  const lines: string[] = [];
  let start = 0;
  let partIndex = 0;
  for (let i = 0; i < text.length; i++) {
    if (text[i] !== "\n") continue;
    while (partIndex < protectedParts.length && protectedParts[partIndex].start + protectedParts[partIndex].source.length <= i) partIndex++;
    const part = protectedParts[partIndex];
    const end = part ? part.start + part.source.length : 0;
    // A fence includes the newline following its closing marker; that newline
    // is a safe boundary, unlike newlines inside its body.
    if (part && part.start <= i && i < end && !(part.kind === "fence" && i === end - 1)) continue;
    lines.push(text.slice(start, i));
    start = i + 1;
  }
  lines.push(text.slice(start));
  return lines;
}

interface Token { text: string; kind: FragmentKind }
function tokens(text: string): Token[] {
  return sourceParts(text).flatMap<Token>((part) => atomic(part)
    ? [{ text: part.source, kind: part.kind }]
    : (part.source.match(/[\p{L}\p{N}_]+|\s+|[^\p{L}\p{N}_\s]/gu) ?? [])
      .map((text) => ({ text, kind: part.kind })));
}

// A wholesale rewrite should remain an ordinary line diff, without unbounded
// fine-diff work on the extension host. jsdiff returns undefined at this limit.
const DIFF_LIMITS = { timeout: 25, maxEditLength: 2000 };

function changedRanges(before: string, after: string): [ChangeRange[], ChangeRange[]] {
  const changes = diffArrays(tokens(before), tokens(after), {
    ...DIFF_LIMITS, comparator: (a, b) => a.text === b.text && a.kind === b.kind,
  });
  if (!changes) return [[{ start: 0, end: before.length }], [{ start: 0, end: after.length }]];
  const removed: ChangeRange[] = [];
  const added: ChangeRange[] = [];
  let left = 0;
  let right = 0;
  for (let i = 0; i < changes.length; i++) {
    const change = changes[i];
    const text = change.value.map((token) => token.text).join("");
    const next = changes[i + 1];
    // Refine a single replaced word/token, rather than finding coincidental
    // matching letters across a rewritten phrase or a formatting change.
    if (change.removed && next?.added && change.value.length === 1 && next.value.length === 1
      && change.value[0].kind === next.value[0].kind
      && change.value[0].kind !== "math" && change.value[0].kind !== "fence") {
      const replacement = next.value.map((token) => token.text).join("");
      const fine = diffChars(text, replacement, DIFF_LIMITS);
      if (fine) {
        for (const run of fine) {
          if (run.removed) removed.push({ start: left, end: left + run.value.length });
          if (run.added) added.push({ start: right, end: right + run.value.length });
          if (!run.added) left += run.value.length;
          if (!run.removed) right += run.value.length;
        }
        i++;
        continue;
      }
    }
    if (change.removed) removed.push({ start: left, end: left + text.length });
    if (change.added) added.push({ start: right, end: right + text.length });
    if (!change.added) left += text.length;
    if (!change.removed) right += text.length;
  }
  return [removed, added];
}

function fragments(text: string, ranges: ChangeRange[]): DiffFragment[] {
  return sourceParts(text).map((part) => {
    const end = part.start + part.source.length;
    const touching = ranges.filter((range) => range.start < end && range.end > part.start);
    const contentEnd = part.contentStart + part.text.length;
    const formatChanged = part.contentStart > part.start && touching.some((range) =>
      range.start < part.contentStart || range.end > contentEnd);
    const whole = atomic(part) || formatChanged;
    return { kind: part.kind, text: part.text, ...(part.display ? { display: true } : {}), changes: touching.length && whole
      ? [{ start: 0, end: part.text.length }]
      : touching.map((range) => ({ start: Math.max(0, range.start - part.contentStart),
        end: Math.min(part.text.length, range.end - part.contentStart) })) };
  });
}

/** Inline alignment covers the whole replacement region, so added/deleted
 * line counts need not match. Lists deliberately retain their set semantics. */
export function diffTextBlocks(before: string, after: string): DiffBlock[] {
  const blocks = groupDiffBlocks(diffLineArrays(
    reviewLines(before.replace(/\r\n/g, "\n")), reviewLines(after.replace(/\r\n/g, "\n")),
  ));
  for (let i = 0; i < blocks.length; i++) {
    const block = blocks[i];
    const next = blocks[i + 1];
    if (block.kind === "del" && next?.kind === "add") {
      const [removed, added] = changedRanges(block.text, next.text);
      block.fragments = fragments(block.text, removed);
      next.fragments = fragments(next.text, added);
      i++;
    } else {
      block.fragments = fragments(block.text, []);
    }
  }
  return blocks;
}

