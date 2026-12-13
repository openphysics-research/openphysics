/** Shared scientific prose reader. Markdown supplies structure; authored TeX
 *  and graph identities are kept separate from Markdown interpretation. */
import MarkdownIt from "markdown-it";
import { resolveLiteratureReference } from "../../literatureReferences";
import { INLINE_MARKDOWN_STYLE, KatexLike, mathAt, splitFences, SplitTexOptions } from "./tex";

export interface ReaderOptions extends SplitTexOptions {
  /** Exact lookup only. Returns the backend's bare node label or draft: handle. */
  resolveReference?: (target: string) => string | null;
  onReference?: (label: string) => void;
  /** Exact catalog identities. Literature links retain their full citation. */
  literatureKeys?: ReadonlySet<string>;
  onLiterature?: (reference: string) => void;
}

/** node: is a reader link scheme, not a new namespace in the graph database. */
export function referenceLabel(target: string): string | null {
  const match = /^(node|draft):([A-Z0-9]+(?:_[A-Z0-9]+)*)$/.exec(target);
  return match ? (match[1] === "node" ? match[2] : target) : null;
}

export const READER_STYLE = `${INLINE_MARKDOWN_STYLE}
.op-reader {
  font-family: "OpenPhysics Latin Modern", "Latin Modern Roman", "Times New Roman", serif;
  font-size: max(15px, 1em);
  line-height: 1.55; white-space: normal; overflow-wrap: anywhere;
  min-width: 0; box-sizing: border-box;
}
/* Keep the editable field and its pencil full-width; limit the reading measure
   of its contents on wide panels. */
.op-reader > * { max-width: 72ch; box-sizing: border-box; }
/* TeX prose and math share a nominal size. KaTeX's default 1.21em is
   intended to match other text faces, rather than Latin Modern. */
.op-reader .katex { font-size: 1em; }
/* Each base is already an unbreakable inline math box. Give its actual
   height/depth a little clearance without preventing KaTeX's line breaks. */
.op-reader-math .katex-html > .base { margin-block: .12em; }
.op-reader p { margin: 0 0 .85em; }
.op-reader > :last-child { margin-bottom: 0; }
.op-reader h1, .op-reader h2, .op-reader h3,
.op-reader h4, .op-reader h5, .op-reader h6 {
  line-height: 1.3; margin: 1.2em 0 .55em; font-weight: 700;
}
.op-reader h1 { font-size: 1.3em; }
.op-reader h2 { font-size: 1.2em; }
.op-reader h3 { font-size: 1.1em; }
.op-reader h4, .op-reader h5, .op-reader h6 { font-size: 1em; }
.op-reader > :first-child { margin-top: 0; }
.op-reader ul, .op-reader ol { margin: .4em 0 .85em; padding-left: 1.6em; }
.op-reader li { margin: .25em 0; }
.op-reader li > p:last-child { margin-bottom: 0; }
.op-reader blockquote {
  margin: .85em 0; padding: 0 .85em;
  border-left: 2px solid var(--vscode-textBlockQuote-border, var(--vscode-panel-border));
}
.op-reader pre.md-fence { white-space: pre; overflow-x: auto; }
.op-reader .op-reader-display {
  display: block; margin: 1em 0; overflow-x: auto; overflow-y: hidden;
  padding: .15em 0;
}
.op-reader .op-reader-display .katex-display { margin: 0; }
.op-reader table { display: block; max-width: 100%; overflow-x: auto; border-collapse: collapse; }
.op-reader th, .op-reader td { padding: .3em .6em; border: 1px solid var(--vscode-panel-border); }
.op-reader a[data-op-reference], .op-reader a[data-op-literature] {
  color: var(--vscode-textLink-foreground); cursor: pointer;
  text-decoration: underline; text-decoration-thickness: 1px;
  text-underline-offset: .15em;
}
.op-reader a[data-op-reference]:hover, .op-reader a[data-op-literature]:hover { color: var(--vscode-textLink-activeForeground, var(--vscode-textLink-foreground)); }
.op-reader a[data-op-reference]:focus-visible, .op-reader a[data-op-literature]:focus-visible { outline: 1px solid var(--vscode-focusBorder); outline-offset: 2px; }
`;

const markdown = new MarkdownIt({ html: false, linkify: false, typographer: false, breaks: false });
// Links are deliberately local graph references. Images/HTML and arbitrary URI
// schemes do not become executable content in a research field.
markdown.disable(["link", "image", "autolink"]);

markdown.inline.ruler.before("escape", "authored_math", (state, silent) => {
  const options = state.env.reader as ReaderOptions;
  const math = mathAt(state.src, state.pos, options.orphanTolerant !== false);
  if (!math) {
    // Preserve unmatched backslash delimiters instead of Markdown unescaping
    // them into ordinary parentheses/brackets in a complete editable field.
    const open = state.src.slice(state.pos, state.pos + 2);
    if (open !== "\\(" && open !== "\\[") return false;
    if (!silent) state.pending += open;
    state.pos += 2;
    return true;
  }
  if (!silent) {
    const token = state.push("authored_math", "", 0);
    token.content = math.value;
    token.meta = { display: math.display, start: state.pos };
  }
  state.pos = math.end;
  return true;
});

// Extend the ordinary paragraph scan only where a display equation protects
// internal newlines from Markdown block syntax. Do not register a paragraph
// terminator: a display within prose must not split the author's paragraph.
markdown.block.ruler.before("lheading", "math_paragraph", (state, start, end, silent) => {
  const terminators = state.md.block.ruler.getRules("paragraph");
  const oldParent = state.parentType;
  state.parentType = "paragraph";
  let next = start, protectedMath = false, headingLevel = 0;
  try {
    for (; next < end; next++) {
      if (state.isEmpty(next)) break;
      const first = state.src.slice(state.bMarks[next] + state.tShift[next], state.eMarks[next]);
      // Setext headings precede paragraphs in Markdown. Their underlines
      // count only outside math, like every other block delimiter here.
      if (next > start && state.sCount[next] >= state.blkIndent
          && state.sCount[next] - state.blkIndent <= 3 && /^(?:=+|-+)[ \t]*$/.test(first)) {
        headingLevel = first[0] === "=" ? 1 : 2;
        break;
      }
      if (next > start && state.sCount[next] >= 0
          && state.sCount[next] - state.blkIndent <= 3
          && terminators.some((rule) => rule(state, next, end, true))) break;
      if (!first.includes("$$") && !first.includes("\\[")) continue;
      // The inline parser respects escapes, code, and earlier inline math.
      const opening: MarkdownIt.Token[] = [];
      state.md.inline.parse(first, state.md, { reader: { orphanTolerant: true } }, opening);
      const candidates = opening.filter((token) => token.type === "authored_math" && token.meta?.display);
      if (!candidates.length) continue;
      const source = state.getLines(next, end, state.blkIndent, false).trimStart();
      // A fence is verbatim, never a source of closers for preceding math.
      const firstChunk = splitFences(source, true)[0];
      if (firstChunk?.kind !== "raw") continue;
      let through = next;
      for (const token of candidates) {
        const from = token.meta?.start;
        if (typeof from !== "number") continue;
        const math = mathAt(firstChunk.value, from, false);
        if (!math?.display) continue;
        protectedMath = true;
        const consumed = source.slice(0, math.end).split("\n").length;
        const newline = source.indexOf("\n", math.end);
        const suffix = source.slice(math.end, newline === -1 ? source.length : newline);
        if (next === start && from === 0 && !suffix.trim()) {
          if (silent) return true;
          const block = state.push("authored_math", "", 0);
          block.content = math.value;
          block.meta = { display: true };
          block.map = [start, start + consumed];
          state.line = start + consumed;
          return true;
        }
        through = Math.max(through, next + consumed - 1);
      }
      next = through;
    }
    if (!protectedMath) return false;
    if (silent) return true;
    const kind = headingLevel ? "heading" : "paragraph";
    const tag = headingLevel ? `h${headingLevel}` : "p";
    const open = state.push(`${kind}_open`, tag, 1);
    open.map = [start, next + (headingLevel ? 1 : 0)];
    const token = state.push("inline", "", 0);
    token.content = state.getLines(start, next, state.blkIndent, false).trim();
    token.children = [];
    token.map = [start, next];
    state.push(`${kind}_close`, tag, -1);
    state.line = next + (headingLevel ? 1 : 0);
    return true;
  } finally {
    state.parentType = oldParent;
  }
});

markdown.inline.ruler.before("backticks", "mathematica_context", (state, silent) => {
  if (state.src[state.pos] !== "`" || state.src[state.pos + 1] === "`"
      || !/[\w`]/.test(state.src[state.pos - 1] ?? "")) return false;
  if (!silent) state.pending += "`";
  state.pos += 1;
  return true;
});

markdown.inline.ruler.before("link", "reader_reference", (state, silent) => {
  if (state.src[state.pos] !== "[") return false;
  const end = state.md.helpers.parseLinkLabel(state, state.pos, false);
  if (end < 0) return false;
  const destinationStart = end + 2;
  if (state.src[end + 1] !== "(") return false;
  // Read the entire parenthesized destination, even if it is malformed. It
  // must not fall back to linking a valid prefix inside an invalid reference.
  let close = destinationStart, depth = 1;
  for (; close < state.posMax; close++) {
    if (state.src[close] === "\\") { close++; continue; }
    if (state.src[close] === "(") depth++;
    if (state.src[close] === ")" && --depth === 0) break;
  }
  const target = state.src.slice(destinationStart, close);
  const next = close < state.posMax ? close + 1 : state.posMax;
  if (!silent) {
    const options = state.env.reader as ReaderOptions;
    const valid = depth === 0 && state.src[state.pos - 1] !== "!";
    const label = valid && referenceLabel(target)
      ? options.resolveReference?.(target) : null;
    const paper = valid && !/^(?:node|draft):/.test(target) && options.literatureKeys
      ? resolveLiteratureReference(target, options.literatureKeys) : null;
    if ((label && options.onReference) || (paper && options.onLiterature)) {
      const token = state.push(paper ? "literature_reference" : "graph_reference", "a", 0);
      token.meta = { target, label: paper?.paperKey ?? label };
      token.children = [];
      // Captions are authored text, including emphasis and inline mathematics.
      // Nested navigation targets are not allowed inside a reference caption.
      state.md.inline.parse(state.src.slice(state.pos + 1, end), state.md,
        { reader: { ...options, resolveReference: undefined, literatureKeys: undefined } }, token.children);
    } else {
      const token = state.push("unresolved_reference", "", 0);
      token.content = state.src.slice(state.pos, next);
    }
  }
  state.pos = next;
  return true;
});

const STRUCTURAL_TAGS = new Set([
  "p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li",
  "blockquote", "strong", "em", "s", "table", "thead", "tbody", "tr", "th", "td",
]);

export function renderReaderInto(
  el: HTMLElement, text: string, katex: KatexLike | null, options: ReaderOptions = {},
): void {
  const doc = el.ownerDocument;
  el.replaceChildren();
  el.classList.add("op-reader");

  function link(target: string, label: string, literature = false): HTMLAnchorElement {
    const a = doc.createElement("a");
    // A paper key is an identity, not a URI scheme. Only the host may turn
    // it into the catalog's PDF path; even modified clicks must stay local.
    a.href = literature ? "#" : target;
    if (literature) a.dataset.opLiterature = target;
    else a.dataset.opReference = label;
    a.title = literature ? target : label;
    a.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      if (literature) options.onLiterature?.(target);
      else options.onReference?.(label);
    });
    return a;
  }

  function prose(parent: HTMLElement, value: string, references: boolean): void {
    let offset = 0;
    if (references && options.resolveReference && options.onReference) {
      const candidates = /(?:node|draft):[A-Z0-9]+(?:_[A-Z0-9]+)*/g;
      for (const match of value.matchAll(candidates)) {
        const start = match.index!;
        const end = start + match[0].length;
        if (/[\w:/.-]/.test(value[start - 1] ?? "") || /[\w:/-]/.test(value[end] ?? "")) continue;
        const label = options.resolveReference(match[0]);
        if (!label) continue;
        parent.appendChild(doc.createTextNode(value.slice(offset, start)));
        const a = link(match[0], label);
        a.textContent = match[0];
        parent.appendChild(a);
        offset = end;
      }
    }
    parent.appendChild(doc.createTextNode(value.slice(offset)));
  }

  function append(parent: HTMLElement, tokens: MarkdownIt.Token[], references = true): void {
    const stack: HTMLElement[] = [parent];
    for (const token of tokens) {
      if (token.hidden) continue;
      const current = stack[stack.length - 1];
      if (token.nesting === -1 && STRUCTURAL_TAGS.has(token.tag)) {
        stack.pop();
      } else if (token.nesting === 1 && STRUCTURAL_TAGS.has(token.tag)) {
        const block = doc.createElement(token.tag);
        if (token.tag === "ol" && token.attrGet("start") !== null) block.setAttribute("start", String(token.attrGet("start")));
        current.appendChild(block);
        stack.push(block);
      } else if (token.type === "inline") {
        append(current, token.children ?? [], references);
      } else if (token.type === "authored_math") {
        const display = token.meta?.display === true;
        const math = doc.createElement("span");
        math.className = display ? "op-reader-display" : "op-reader-math";
        if (katex) {
          try { katex.render(token.content, math, { displayMode: display, throwOnError: false }); }
          catch { math.textContent = token.content; }
        } else math.textContent = token.content;
        current.appendChild(math);
      } else if (token.type === "graph_reference" || token.type === "literature_reference") {
        const a = link(String(token.meta!.target), String(token.meta!.label), token.type === "literature_reference");
        append(a, token.children ?? [], false);
        current.appendChild(a);
      } else if (token.type === "code_inline" || token.type === "fence" || token.type === "code_block") {
        const code = doc.createElement(token.type === "code_inline" ? "code" : "pre");
        code.className = token.type === "code_inline" ? "md-code" : "md-fence";
        code.textContent = token.content;
        current.appendChild(code);
      } else if (token.type === "softbreak") current.appendChild(doc.createTextNode("\n"));
      else if (token.type === "hardbreak" || token.type === "hr") current.appendChild(doc.createElement(token.tag));
      else prose(current, token.content, references && token.type === "text");
    }
  }
  append(el, markdown.parse(text, { reader: options }));
}
