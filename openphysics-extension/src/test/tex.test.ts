import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import { JSDOM } from "jsdom";

import { KatexLike, renderTexInto, splitInlineMarkdown, splitTex } from "../webview/graph/tex";

describe("splitTex", () => {
  it("splits inline and display math with SmartField delimiters", () => {
    const segments = splitTex("the charge $Q_n$ obeys $$[Q_n, H] = 0$$ and \\(c_0\\) with \\[x\\]");
    assert.deepEqual(
      segments.map((s) => [s.kind, s.display]),
      [
        ["text", false],
        ["math", false],
        ["text", false],
        ["math", true],
        ["text", false],
        ["math", false],
        ["text", false],
        ["math", true],
      ],
    );
    assert.equal(segments[1].value, "Q_n");
    assert.equal(segments[3].value, "[Q_n, H] = 0");
  });

  it("keeps plain text plain", () => {
    assert.deepEqual(splitTex("no math here"), [
      { kind: "text", value: "no math here", display: false },
    ]);
  });

  it("renders truncation-orphaned math to the end of the text", () => {
    const segments = splitTex("prefix $\\alpha + \\beta …");
    assert.equal(segments.length, 2);
    assert.equal(segments[1].kind, "math");
    assert.equal(segments[1].value, "\\alpha + \\beta …");
  });

  it("prefers $$ over $ at the same position", () => {
    const segments = splitTex("$$x$$");
    assert.deepEqual(segments, [{ kind: "math", value: "x", display: true }]);
  });
});

describe("splitTex — backslash escapes", () => {
  it("keeps an escaped delimiter from opening math", () => {
    assert.deepEqual(splitTex("it cost \\$5 flat"), [
      { kind: "text", value: "it cost \\$5 flat", display: false },
    ]);
    assert.deepEqual(splitTex("\\$5 to \\$9"), [
      { kind: "text", value: "\\$5 to \\$9", display: false },
    ]);
  });

  it("keeps an escaped $ from closing math", () => {
    // Previously the closer scan was a plain indexOf, so the escaped `$` cut the
    // span short and the rest re-read as text plus an empty span.
    assert.deepEqual(splitTex("$a \\$ b$ after"), [
      { kind: "math", value: "a \\$ b", display: false },
      { kind: "text", value: " after", display: false },
    ]);
    assert.deepEqual(splitTex("$$a \\$$ b$$"), [
      { kind: "math", value: "a \\$$ b", display: true },
    ]);
    assert.deepEqual(splitTex("\\(u \\$ v\\)"), [{ kind: "math", value: "u \\$ v", display: false }]);
  });

  it("closes a bracket span on its own closer, which is already a backslash pair", () => {
    assert.deepEqual(splitTex("\\[x \\] y\\] z"), [
      { kind: "math", value: "x ", display: true },
      { kind: "text", value: " y\\] z", display: false },
    ]);
    // the escape still skips other pairs while scanning for that closer
    assert.deepEqual(splitTex("\\[a \\\\] b\\]"), [
      { kind: "math", value: "a \\\\] b", display: true },
    ]);
  });

  it("reads an escaped backslash before a bracket as literal, not an opener", () => {
    // `\\` is a TeX line break; the `[` after it starts a bracket group, not math.
    assert.deepEqual(splitTex("row \\\\[2pt] next"), [
      { kind: "text", value: "row \\\\[2pt] next", display: false },
    ]);
    assert.deepEqual(splitTex("\\\\(z\\\\)"), [
      { kind: "text", value: "\\\\(z\\\\)", display: false },
    ]);
  });

  it("leaves a backslash that escapes nothing in particular alone", () => {
    for (const text of ["\\alpha in prose", "a \\\\ b", "trailing \\"]) {
      assert.deepEqual(splitTex(text), [{ kind: "text", value: text, display: false }], text);
    }
  });

  it("still opens math on a bare delimiter", () => {
    assert.deepEqual(splitTex("\\(y\\) and \\[z\\]"), [
      { kind: "math", value: "y", display: false },
      { kind: "text", value: " and ", display: false },
      { kind: "math", value: "z", display: true },
    ]);
  });
});

describe("splitTex — orphanTolerant", () => {
  // The workbench renders daemon-truncated statements, so an opener the cut
  // orphaned still renders; a smart-field holds the whole value, so there the
  // opener is just a character the author typed.
  it("renders an orphaned opener by default", () => {
    assert.deepEqual(splitTex("prefix $\\alpha"), [
      { kind: "text", value: "prefix ", display: false },
      { kind: "math", value: "\\alpha", display: false },
    ]);
  });

  it("leaves an orphaned opener and everything after it literal when off", () => {
    for (const text of ["prefix $\\alpha", "unclosed $$abc", "unclosed \\[x^2", "$", "$$"]) {
      assert.deepEqual(
        splitTex(text, { orphanTolerant: false }),
        [{ kind: "text", value: text, display: false }],
        text,
      );
    }
  });

  it("still closes what does close when off", () => {
    assert.deepEqual(splitTex("$a$ then $b", { orphanTolerant: false }), [
      { kind: "math", value: "a", display: false },
      { kind: "text", value: " then $b", display: false },
    ]);
  });
});

describe("splitInlineMarkdown", () => {
  it("renders code, bold and italic", () => {
    assert.deepEqual(splitInlineMarkdown("the `--dry-run` flag is **required**, not *optional*"), [
      { kind: "text", value: "the " },
      { kind: "code", value: "--dry-run" },
      { kind: "text", value: " flag is " },
      { kind: "bold", value: "required" },
      { kind: "text", value: ", not " },
      { kind: "italic", value: "optional" },
    ]);
  });

  it("leaves an opener followed by a space literal", () => {
    for (const text of ["** bold** here", "* italic* here", "` code` here"]) {
      assert.deepEqual(splitInlineMarkdown(text), [{ kind: "text", value: text }], text);
    }
  });

  it("leaves a closer preceded by a space literal", () => {
    for (const text of ["**bold ** here", "*italic * here", "`code ` here"]) {
      assert.deepEqual(splitInlineMarkdown(text), [{ kind: "text", value: text }], text);
    }
  });

  it("leaves unmatched markers literal", () => {
    for (const text of ["**bold with no closer", "*italic with no closer", "`code with no closer"]) {
      assert.deepEqual(splitInlineMarkdown(text), [{ kind: "text", value: text }], text);
    }
  });

  it("never spans a line break", () => {
    for (const text of ["**bold\nacross**", "*italic\nacross*", "`code\nacross`"]) {
      assert.deepEqual(splitInlineMarkdown(text), [{ kind: "text", value: text }], text);
    }
  });

  it("prefers ** over * at the same position", () => {
    assert.deepEqual(splitInlineMarkdown("**both**"), [{ kind: "bold", value: "both" }]);
  });

  it("leaves a lone * in prose literal", () => {
    assert.deepEqual(splitInlineMarkdown("2 * 3 = 6"), [{ kind: "text", value: "2 * 3 = 6" }]);
  });

  it("leaves a lone backtick literal", () => {
    assert.deepEqual(splitInlineMarkdown("a ` b"), [{ kind: "text", value: "a ` b" }]);
  });

  it("protects markers inside a code span", () => {
    assert.deepEqual(splitInlineMarkdown("`**a** and *b*`"), [
      { kind: "code", value: "**a** and *b*" },
    ]);
  });

  it("keeps emphasis from crossing a code span", () => {
    assert.deepEqual(splitInlineMarkdown("**a `b` c**"), [
      { kind: "text", value: "**a " },
      { kind: "code", value: "b" },
      { kind: "text", value: " c**" },
    ]);
  });

  it("takes the shortest backtick match", () => {
    assert.deepEqual(splitInlineMarkdown("`a` and `b`"), [
      { kind: "code", value: "a" },
      { kind: "text", value: " and " },
      { kind: "code", value: "b" },
    ]);
  });
});

describe("renderTexInto", () => {
  // no global `document` is installed: the renderer builds nodes in the
  // element's own document, so it works in any realm a caller hands it.
  const dom = new JSDOM("<body></body>");

  const fakeKatex: KatexLike = {
    render(tex, element) {
      element.textContent = `[katex:${tex}]`;
    },
  };

  it("renders math through katex and text as text nodes", () => {
    const el = dom.window.document.createElement("div");
    renderTexInto(el as unknown as HTMLElement, "energy $E = mc^2$ conserved", fakeKatex);
    assert.equal(el.textContent, "energy [katex:E = mc^2] conserved");
  });

  it("degrades to plain text without katex", () => {
    const el = dom.window.document.createElement("div");
    renderTexInto(el as unknown as HTMLElement, "energy $E$", null);
    assert.equal(el.textContent, "energy E");
  });

  it("renders inline markdown as code, strong and em elements", () => {
    const el = dom.window.document.createElement("div");
    renderTexInto(
      el as unknown as HTMLElement,
      "run `op sync` — **now**, or *soon*",
      fakeKatex,
    );
    const code = el.querySelector("code");
    assert.equal(code?.textContent, "op sync");
    assert.equal(code?.className, "md-code");
    assert.equal(el.querySelector("strong")?.textContent, "now");
    assert.equal(el.querySelector("em")?.textContent, "soon");
    assert.equal(el.textContent, "run op sync — now, or soon");
  });

  it("leaves markdown markers inside math untouched", () => {
    const el = dom.window.document.createElement("div");
    renderTexInto(el as unknown as HTMLElement, "$a*b*c$ and $**x**$", fakeKatex);
    assert.equal(el.textContent, "[katex:a*b*c] and [katex:**x**]");
    assert.equal(el.querySelector("em"), null);
    assert.equal(el.querySelector("strong"), null);
    assert.equal(el.querySelector("code"), null);
  });

  it("leaves math markers literal without katex too", () => {
    const el = dom.window.document.createElement("div");
    renderTexInto(el as unknown as HTMLElement, "$a*b*c$", null);
    assert.equal(el.textContent, "a*b*c");
    assert.equal(el.querySelector("em"), null);
  });

  it("passes the orphan-tolerance option through to the tokenizer", () => {
    const el = dom.window.document.createElement("div");
    renderTexInto(el as unknown as HTMLElement, "costs $5 today", fakeKatex, {
      orphanTolerant: false,
    });
    assert.equal(el.textContent, "costs $5 today");
    renderTexInto(el as unknown as HTMLElement, "costs $5 today", fakeKatex);
    assert.equal(el.textContent, "costs [katex:5 today]");
  });

  it("renders math, code and bold on one line", () => {
    const el = dom.window.document.createElement("div");
    renderTexInto(
      el as unknown as HTMLElement,
      "with $E = mc^2$ the `energy` field is **conserved**",
      fakeKatex,
    );
    assert.deepEqual(
      Array.from(el.childNodes).map((n) => n.nodeName),
      ["#text", "SPAN", "#text", "CODE", "#text", "STRONG"],
    );
    assert.equal(el.textContent, "with [katex:E = mc^2] the energy field is conserved");
  });

  it("renders a fenced block preformatted, with no inline or katex pass", () => {
    const el = dom.window.document.createElement("div");
    renderTexInto(
      el as unknown as HTMLElement,
      "step:\n```pseudocode\nR \u2190 x*y + z*w\ncost $5\n```\ndone",
      fakeKatex,
    );

    assert.deepEqual(
      Array.from(el.childNodes).map((n) => n.nodeName),
      ["#text", "PRE", "#text"],
    );
    const block = el.querySelector("pre");
    assert.equal(block?.className, "md-fence");
    assert.equal(block?.textContent, "R \u2190 x*y + z*w\ncost $5");
    assert.equal(block?.querySelector("em"), null);
    assert.equal(block?.querySelector("span"), null);
    assert.equal(el.textContent, "step:\nR \u2190 x*y + z*w\ncost $5done");
  });
});

describe("splitInlineMarkdown — Mathematica context marks", () => {
  it("keeps a context mark inside a call literal while a later span renders", () => {
    assert.deepEqual(splitInlineMarkdown('Needs["FCLoop`"] then run `integrate`'), [
      { kind: "text", value: 'Needs["FCLoop`"] then run ' },
      { kind: "code", value: "integrate" },
    ]);
  });

  it("keeps a Package`symbol reference literal next to a real code span", () => {
    assert.deepEqual(splitInlineMarkdown("the symbol Global`x and `code`"), [
      { kind: "text", value: "the symbol Global`x and " },
      { kind: "code", value: "code" },
    ]);
  });

  it("leaves bare context marks alone entirely", () => {
    assert.deepEqual(splitInlineMarkdown("load FeynCalc` first, then Global`y"), [
      { kind: "text", value: "load FeynCalc` first, then Global`y" },
    ]);
  });
});

describe("splitTex — fenced blocks", () => {
  it("keeps a pseudo-code block verbatim, arithmetic and all", () => {
    // The committed coder_v example: `*` is multiplication here, and the
    // inline pass used to read `y + z` as italics.
    const text = "S2) Impose the identity:\n"
      + "```pseudocode\n"
      + "for each structure O_a:\n"
      + "    R ← x*y + z*w\n"
      + "```\n"
      + "Implemented in `bianchi.py`.";

    assert.deepEqual(splitTex(text), [
      { kind: "text", value: "S2) Impose the identity:\n", display: false },
      {
        kind: "code",
        value: "for each structure O_a:\n    R \u2190 x*y + z*w",
        display: true,
      },
      { kind: "text", value: "Implemented in `bianchi.py`.", display: false },
    ]);
  });

  it("takes fences ahead of the math delimiters", () => {
    const segments = splitTex("before $a$\n```\ncost $5 and $9\n```\nafter $b$");
    assert.deepEqual(segments, [
      { kind: "text", value: "before ", display: false },
      { kind: "math", value: "a", display: false },
      { kind: "text", value: "\n", display: false },
      { kind: "code", value: "cost $5 and $9", display: true },
      { kind: "text", value: "after ", display: false },
      { kind: "math", value: "b", display: false },
    ]);
  });

  it("drops the info string and accepts tildes", () => {
    assert.deepEqual(splitTex("~~~ python\nx = 1\n~~~"), [
      { kind: "code", value: "x = 1", display: true },
    ]);
  });

  it("closes only on a fence of the same character and at least the same length", () => {
    assert.deepEqual(splitTex("````\n```\ninner\n```\n````"), [
      { kind: "code", value: "```\ninner\n```", display: true },
    ]);
    assert.deepEqual(splitTex("```\n~~~\n```"), [
      { kind: "code", value: "~~~", display: true },
    ]);
  });

  it("de-indents the block by the opener's own indentation", () => {
    assert.deepEqual(splitTex("  ```\n  a\n      b\n  ```"), [
      { kind: "code", value: "a\n    b", display: true },
    ]);
  });

  it("leaves a line of inline code alone", () => {
    const text = "``` is not a fence when `a` follows on the line";
    assert.deepEqual(splitTex(text), [{ kind: "text", value: text, display: false }]);
  });

  it("reads an unclosed fence to the end only where an opener can be orphaned", () => {
    // The workbench renders daemon-truncated text, so the cut is what orphaned
    // the fence; a smart field holds the whole value, so the line is literal.
    assert.deepEqual(splitTex("intro\n```\nx = 1"), [
      { kind: "text", value: "intro\n", display: false },
      { kind: "code", value: "x = 1", display: true },
    ]);
    assert.deepEqual(splitTex("intro\n```\nx = 1", { orphanTolerant: false }), [
      { kind: "text", value: "intro\n```\nx = 1", display: false },
    ]);
  });

  it("scopes a tolerated orphan opener to the text between fences", () => {
    // Orphan tolerance answers "the cut truncated this", and a fence is a hard
    // boundary the cut cannot have crossed — so the swallow stops there, and
    // one value can carry more than one orphan span.
    assert.deepEqual(splitTex("a $b\n```\nfence\n```\nc $d"), [
      { kind: "text", value: "a ", display: false },
      { kind: "math", value: "b\n", display: false },
      { kind: "code", value: "fence", display: true },
      { kind: "text", value: "c ", display: false },
      { kind: "math", value: "d", display: false },
    ]);
  });

  it("handles CRLF text and an empty block", () => {
    assert.deepEqual(splitTex("a\r\n```\r\nb\r\n```\r\nc"), [
      { kind: "text", value: "a\r\n", display: false },
      { kind: "code", value: "b", display: true },
      { kind: "text", value: "c", display: false },
    ]);
    assert.deepEqual(splitTex("```\n```"), [{ kind: "code", value: "", display: true }]);
  });
});
