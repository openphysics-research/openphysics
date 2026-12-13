/**
 * TeX splitting + KaTeX glue for every webview text surface — the graph
 * workbench and the smart-field runtime both tokenize here. Delimiters are
 * $…$, $$…$$, \(…\), \[…\]; a backslash takes the character after it, so `\$`
 * neither opens a span nor closes one (a `\]` or `\)` is the closer itself and
 * still closes). Text segments then take a minimal pass of inline markdown (`code`,
 * **bold**, *italic*); math segments are already split off by then, so TeX
 * markup never meets the markdown tokenizer.
 *
 * Fenced blocks are taken first, ahead of the delimiters: a fence's content is
 * verbatim, and pseudo-code legitimately holds `$`, `*` and `_`. Nothing inside
 * one is split or emphasised — `R ← x*y + z*w` is arithmetic, not italics.
 *
 * The one axis the two surfaces differ on is `orphanTolerant` — see
 * `SplitTexOptions`.
 */

export interface TexSegment {
  kind: "text" | "math" | "code";
  value: string;
  display: boolean;
}

const OPENERS: Array<{ open: string; close: string; display: boolean }> = [
  { open: "$$", close: "$$", display: true },
  { open: "\\[", close: "\\]", display: true },
  { open: "\\(", close: "\\)", display: false },
  { open: "$", close: "$", display: false },
];

export interface SplitTexOptions {
  /**
   * How an opener that never closes is read. The workbench renders statements
   * the daemon truncates at 460 chars, so an opener orphaned by the cut still
   * renders best-effort (`true`, the default). A smart-field holds the whole
   * value and no cut can orphan anything, so there the opener and everything
   * after it stay literal (`false`) — otherwise a lone `$` typed in prose would
   * swallow the rest of the line into math.
   *
   * The same answer governs an unclosed fence. Fences are taken first, so a
   * tolerated orphan math opener runs to the end of the text *between* fences,
   * not to the end of the whole value — one input can therefore yield several
   * orphan spans, one per stretch of text a fence interrupts.
   */
  orphanTolerant?: boolean;
}

/** Index of `close` at or after `from`, skipping backslash-escaped pairs; -1
 *  when the span never closes. */
function findMathEnd(text: string, from: number, close: string): number {
  let j = from;
  while (j < text.length) {
    if (text.startsWith(close, j)) return j;
    if (text[j] === "\\") {
      j += 2;
      continue;
    }
    j += 1;
  }
  return -1;
}

/** Read one authored math span without interpreting its contents as Markdown. */
export function mathAt(text: string, from: number, orphanTolerant = false):
  { value: string; display: boolean; end: number } | null {
  const opener = OPENERS.find((o) => text.startsWith(o.open, from));
  if (!opener) return null;
  const start = from + opener.open.length;
  const close = findMathEnd(text, start, opener.close);
  if (close === -1 && !orphanTolerant) return null;
  return {
    value: text.slice(start, close === -1 ? text.length : close),
    display: opener.display,
    end: close === -1 ? text.length : close + opener.close.length,
  };
}

/** One fenced block's opener, as CommonMark reads it. */
interface Fence {
  /** Leading spaces on the opening line; content is de-indented by up to this. */
  indent: number;
  char: "`" | "~";
  length: number;
}

const FENCE_OPEN_RE = /^( {0,3})(`{3,}|~{3,})(.*)$/;
const FENCE_CLOSE_RE = /^ {0,3}(`{3,}|~{3,})[ \t]*$/;

function fenceOpener(line: string): Fence | null {
  const match = FENCE_OPEN_RE.exec(line);
  if (!match) return null;
  const char = match[2][0] as "`" | "~";
  // A backtick fence's info string may not itself contain a backtick, which is
  // what keeps a line of inline code from opening a block.
  if (char === "`" && match[3].includes("`")) return null;
  return { indent: match[1].length, char, length: match[2].length };
}

/** A closer is the same character, at least as long, and carries no info string. */
function closesFence(line: string, open: Fence): boolean {
  const match = FENCE_CLOSE_RE.exec(line);
  return Boolean(match && match[1][0] === open.char && match[1].length >= open.length);
}

function stripIndent(line: string, indent: number): string {
  let cut = 0;
  while (cut < indent && line[cut] === " ") cut += 1;
  return line.slice(cut);
}

interface RawLine {
  readonly text: string;
  /** Offset of the line's first character. */
  readonly start: number;
  /** Offset of the next line's first character (past CR, LF, or CRLF). */
  readonly nextStart: number;
}

function scanLines(text: string): RawLine[] {
  const lines: RawLine[] = [];
  let i = 0;
  for (;;) {
    let end = i;
    while (end < text.length && text[end] !== "\n" && text[end] !== "\r") end += 1;
    const nextStart = end < text.length
      ? (text[end] === "\r" && text[end + 1] === "\n" ? end + 2 : end + 1)
      : end;
    lines.push({ text: text.slice(i, end), start: i, nextStart });
    if (end >= text.length) return lines;
    i = nextStart;
  }
}

interface Chunk {
  readonly kind: "raw" | "code";
  readonly value: string;
  /** Source extent, including fence markers, for consumers annotating prose. */
  readonly start: number;
  readonly end: number;
}

/**
 * Cut the fenced blocks out, leaving the text between them untouched.
 *
 * A fence closes on the first line that is the same character, at least as
 * long, and nothing else — so a shorter fence inside a longer one is content,
 * which is how a block quoting fenced code nests. An opener that never closes
 * follows the same rule the math delimiters do: the workbench renders text the
 * daemon truncated, where the cut is what orphaned the fence, so it reads to
 * the end; a smart field holds the whole value, so an unclosed fence there is
 * a literal line the user typed.
 */
export function splitFences(text: string, orphanTolerant: boolean): Chunk[] {
  const lines = scanLines(text);
  const chunks: Chunk[] = [];
  let rawStart = 0;
  const pushRaw = (end: number): void => {
    if (end > rawStart) chunks.push({ kind: "raw", value: text.slice(rawStart, end), start: rawStart, end });
  };
  let i = 0;
  while (i < lines.length) {
    const open = fenceOpener(lines[i].text);
    if (!open) {
      i += 1;
      continue;
    }
    let close = -1;
    for (let j = i + 1; j < lines.length; j += 1) {
      if (closesFence(lines[j].text, open)) {
        close = j;
        break;
      }
    }
    if (close === -1 && !orphanTolerant) {
      i += 1;
      continue;
    }
    pushRaw(lines[i].start);
    const body = lines.slice(i + 1, close === -1 ? lines.length : close);
    chunks.push({
      kind: "code",
      value: body.map((line) => stripIndent(line.text, open.indent)).join("\n"),
      start: lines[i].start,
      end: close === -1 ? text.length : lines[close].nextStart,
    });
    if (close === -1) {
      rawStart = text.length;
      return chunks;
    }
    rawStart = lines[close].nextStart;
    i = close + 1;
  }
  pushRaw(text.length);
  return chunks;
}

export function splitTex(text: string, options: SplitTexOptions = {}): TexSegment[] {
  const orphanTolerant = options.orphanTolerant !== false;
  const segments: TexSegment[] = [];
  for (const chunk of splitFences(text, orphanTolerant)) {
    if (chunk.kind === "code") {
      segments.push({ kind: "code", value: chunk.value, display: true });
      continue;
    }
    segments.push(...splitMath(chunk.value, orphanTolerant));
  }
  return segments;
}

function splitMath(text: string, orphanTolerant: boolean): TexSegment[] {
  const segments: TexSegment[] = [];
  let plain = "";
  let i = 0;
  const flush = (): void => {
    if (plain) {
      segments.push({ kind: "text", value: plain, display: false });
      plain = "";
    }
  };
  while (i < text.length) {
    const opener = OPENERS.find((o) => text.startsWith(o.open, i));
    if (!opener) {
      // A backslash takes the next character with it, so `\$` stays literal and
      // `\\[` reads as an escaped backslash before a bracket, not an opener.
      const step = text[i] === "\\" ? 2 : 1;
      plain += text.slice(i, i + step);
      i += step;
      continue;
    }
    const start = i + opener.open.length;
    const end = findMathEnd(text, start, opener.close);
    if (end === -1) {
      if (!orphanTolerant) {
        plain += text.slice(i);
        break;
      }
      flush();
      segments.push({ kind: "math", value: text.slice(start), display: opener.display });
      return segments;
    }
    flush();
    segments.push({ kind: "math", value: text.slice(start, end), display: opener.display });
    i = end + opener.close.length;
  }
  flush();
  return segments;
}

/**
 * One inline-markdown run inside a text segment. `value` is the literal text
 * to render; the markers are stripped from every kind but `text`.
 */
export interface InlineSpan {
  kind: "text" | "code" | "bold" | "italic";
  value: string;
}

/** CSS for the code spans and fenced blocks `renderTexInto` emits; concatenate
 *  into the host surface's `<style>` block. */
export const INLINE_MARKDOWN_STYLE = `
.md-code {
  font-family: var(--vscode-editor-font-family, monospace); font-size: 0.94em;
  color: var(--vscode-textPreformat-foreground, var(--vscode-foreground));
  background: var(--vscode-textPreformat-background, var(--vscode-textCodeBlock-background));
  border: 1px solid var(--vscode-panel-border); border-radius: 3px; padding: 0 4px;
}
.md-fence {
  font-family: var(--vscode-editor-font-family, monospace); font-size: 0.94em;
  color: var(--vscode-textPreformat-foreground, var(--vscode-foreground));
  background: var(--vscode-textCodeBlock-background, var(--vscode-textPreformat-background));
  border: 1px solid var(--vscode-panel-border); border-radius: 3px;
  margin: 4px 0; padding: 6px 8px; white-space: pre; overflow-x: auto;
}
`;

function isSpace(ch: string | undefined): boolean {
  return ch === undefined || /\s/.test(ch);
}

/** Index of the first line break at or after `from`, else the end of the text. */
function lineEnd(text: string, from: number): number {
  for (let j = from; j < text.length; j += 1) {
    if (text[j] === "\n" || text[j] === "\r") return j;
  }
  return text.length;
}

/** Backtick spans: same-line, shortest match, no escaping. */
function splitCode(text: string): InlineSpan[] {
  const spans: InlineSpan[] = [];
  let plain = "";
  let i = 0;
  const flush = (): void => {
    if (plain) {
      spans.push({ kind: "text", value: plain });
      plain = "";
    }
  };
  while (i < text.length) {
    if (text[i] !== "`") {
      plain += text[i];
      i += 1;
      continue;
    }
    const close = text.indexOf("`", i + 1);
    const matched =
      close > i + 1 &&
      close < lineEnd(text, i) &&
      !isSpace(text[i + 1]) &&
      !isSpace(text[close - 1]);
    if (!matched) {
      plain += text[i];
      i += 1;
      continue;
    }
    flush();
    spans.push({ kind: "code", value: text.slice(i + 1, close) });
    i = close + 1;
  }
  flush();
  return spans;
}

/** First same-line `marker` after `from` carrying a non-space immediately before it. */
function findCloser(text: string, marker: string, from: number): number {
  const stop = lineEnd(text, from);
  let j = text.indexOf(marker, from + 1);
  while (j !== -1 && j < stop) {
    if (!isSpace(text[j - 1])) return j;
    j = text.indexOf(marker, j + 1);
  }
  return -1;
}

/** `**bold**` / `*italic*` over the text the code pass left alone. */
function splitEmphasis(text: string): InlineSpan[] {
  const spans: InlineSpan[] = [];
  let plain = "";
  let i = 0;
  const flush = (): void => {
    if (plain) {
      spans.push({ kind: "text", value: plain });
      plain = "";
    }
  };
  while (i < text.length) {
    if (text[i] !== "*") {
      plain += text[i];
      i += 1;
      continue;
    }
    // ** wins over * at the same position and never falls back to it: a `**`
    // that finds no closer stays literal rather than re-reading as italic.
    const marker = text.startsWith("**", i) ? "**" : "*";
    const start = i + marker.length;
    const close = isSpace(text[start]) ? -1 : findCloser(text, marker, start);
    if (close === -1) {
      plain += marker;
      i += marker.length;
      continue;
    }
    flush();
    spans.push({ kind: marker === "**" ? "bold" : "italic", value: text.slice(start, close) });
    i = close + marker.length;
  }
  flush();
  return spans;
}

/**
 * Tokenize one text segment into inline-markdown runs. Single pass, no
 * nesting: code first, so markers inside backticks are protected, then
 * emphasis over what is left. An opener counts only with a non-space
 * immediately after it, a closer only with a non-space immediately before it,
 * and neither spans a line break; everything else stays literal.
 */
export function splitInlineMarkdown(text: string): InlineSpan[] {
  const spans: InlineSpan[] = [];
  for (const run of splitCode(text)) {
    if (run.kind === "text") spans.push(...splitEmphasis(run.value));
    else spans.push(run);
  }
  return spans;
}

const INLINE_TAG: Record<Exclude<InlineSpan["kind"], "text">, string> = {
  code: "code",
  bold: "strong",
  italic: "em",
};

/** Append a text segment's inline-markdown runs as DOM nodes. */
function appendInline(el: HTMLElement, text: string): void {
  const doc = el.ownerDocument;
  for (const span of splitInlineMarkdown(text)) {
    if (span.kind === "text") {
      el.appendChild(doc.createTextNode(span.value));
      continue;
    }
    const node = doc.createElement(INLINE_TAG[span.kind]);
    if (span.kind === "code") node.className = "md-code";
    node.textContent = span.value;
    el.appendChild(node);
  }
}

export interface KatexLike {
  render(tex: string, element: HTMLElement, options?: Record<string, unknown>): void;
}

/** Render mixed text/TeX into an element; text keeps its inline markdown. */
export function renderTexInto(
  el: HTMLElement,
  text: string,
  katex: KatexLike | null,
  options: SplitTexOptions = {},
): void {
  const doc = el.ownerDocument;
  el.textContent = "";
  for (const segment of splitTex(text, options)) {
    if (segment.kind === "text") {
      appendInline(el, segment.value);
      continue;
    }
    if (segment.kind === "code") {
      // Verbatim: no inline pass, no KaTeX, and the whitespace as written.
      const block = doc.createElement("pre");
      block.className = "md-fence";
      block.textContent = segment.value;
      el.appendChild(block);
      continue;
    }
    if (!katex) {
      el.appendChild(doc.createTextNode(segment.value));
      continue;
    }
    const span = doc.createElement(segment.display ? "div" : "span");
    if (segment.display) span.style.margin = "4px 0";
    try {
      katex.render(segment.value, span, {
        displayMode: segment.display,
        throwOnError: false,
      });
    } catch {
      span.textContent = segment.value;
    }
    el.appendChild(span);
  }
}
