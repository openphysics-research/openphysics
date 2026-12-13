import assert from "node:assert/strict";
import { test } from "node:test";
import { JSDOM } from "jsdom";
import { referenceLabel, renderReaderInto, ReaderOptions } from "../webview/graph/reader";
import { KatexLike } from "../webview/graph/tex";

function reader(source: string, options: ReaderOptions = {}) {
  const dom = new JSDOM("<body><article></article></body>");
  const el = dom.window.document.querySelector("article")!;
  const math: Array<{ tex: string; display: boolean }> = [];
  const katex: KatexLike = { render(tex, target, settings) {
    math.push({ tex, display: settings?.displayMode === true });
    target.textContent = tex;
  } };
  renderReaderInto(el as unknown as HTMLElement, source, katex, { orphanTolerant: false, ...options });
  return { dom, el, math };
}

test("reader gives prose real paragraphs, headings, nested lists and quotes", () => {
  const { el } = reader("## Derivation\n\nOne wrapped\nparagraph.\n\nAnother.\n\n1. First\n   - Nested\n2. Second\n\n> A qualification.");
  assert.equal(el.querySelector("h2")?.textContent, "Derivation");
  assert.equal(el.querySelector("p")?.textContent, "One wrapped\nparagraph.");
  assert.equal(el.querySelectorAll(":scope > p").length, 2);
  assert.equal(el.querySelectorAll("ol > li").length, 2);
  assert.equal(el.querySelector("ol ul li")?.textContent, "Nested");
  assert.equal(el.querySelector("blockquote p")?.textContent, "A qualification.");
});

test("all four TeX delimiters retain the author's inline/display choice", () => {
  const { math } = reader(String.raw`Inline $x_i^2$ and \(y_j\).

Display $$z_k$$ here.

\[
\begin{aligned}
a &= b \\
c &= d
\end{aligned}
\]`);
  assert.deepEqual(math.map(({ display }) => display), [false, false, true, true]);
  assert.equal(math[0].tex, "x_i^2");
  assert.ok(math[3].tex.includes(String.raw`a &= b \\`));
});

test("display TeX with blank lines and Markdown punctuation remains one equation", () => {
  const { el, math } = reader("Before.\n\n$$\nx*y*z\n\n# x & y\n$$\n\nAfter.");
  assert.deepEqual(math, [{ tex: "\nx*y*z\n\n# x & y\n", display: true }]);
  assert.equal(el.querySelectorAll("em,h1").length, 0);
  assert.equal(el.querySelectorAll(":scope > p").length, 2);
});

test("display math preserves prefix/suffix prose and shields its body from block Markdown", () => {
  for (const source of ["Start $$\na*b\n\n# x\n$$ end", "$$\n# x\n$$ end", "**Start $$\n# x\n$$ end**"]) {
    const { el, math } = reader(source);
    assert.equal(math.length, 1, source);
    assert.equal(math[0].display, true);
    assert.ok(math[0].tex.includes("# x"));
    assert.equal(el.querySelector("h1"), null);
    assert.ok(el.textContent!.includes("end"));
  }
});

test("display equations preserve surrounding soft lines as one prose paragraph", () => {
  for (const source of [
    "Before $$\nx\n$$ after\ncontinues",
    "$$\nx\n$$ after\ncontinues",
    "A line\n$$x$$ and next",
    "First line\nSecond $$\n\n# x\n$$ after\ncontinues",
  ]) {
    const { el, math } = reader(source + "\n## Heading\n\n- Item");
    assert.equal(math.length, 1, source);
    assert.equal(el.querySelectorAll(":scope > p").length, 1, source);
    assert.equal(el.querySelector("h2")?.textContent, "Heading");
    assert.equal(el.querySelector("li")?.textContent, "Item");
  }
});

test("math cannot take its closing delimiter from a later fenced code block", () => {
  for (const closeFence of ["```\nAfter", ""]) {
    const { el, math } = reader("$$\nnot closed\n```tex\n$$\n" + closeFence);
    assert.equal(math.length, 0);
    assert.equal(el.querySelector("pre")?.textContent, "$$\n");
    if (closeFence) assert.ok(el.textContent!.endsWith("After"));
  }
});

test("setext headings outside math retain their normal Markdown meaning", () => {
  for (const [underline, tag] of [["=======", "h1"], ["-------", "h2"]]) {
    const { el, math } = reader(`Heading\n${underline}\nLater $$\nx\n\n${underline}\n$$`);
    assert.equal(el.querySelector(tag)?.textContent, "Heading");
    assert.equal(math.length, 1);
    assert.ok(math[0].tex.includes(underline));
    const caption = reader(`Heading $$x$$\n${underline}`);
    assert.equal(caption.el.querySelector(tag)?.textContent, "Heading x");
    assert.equal(caption.math.length, 1);
  }
});

test("fences and inline code protect TeX and reference-looking content", () => {
  const { el, math } = reader("`$x$ node:KNOWN`\n\n```wl\n$x$ *y* [known](node:KNOWN)\n```", {
    resolveReference: referenceLabel, onReference() { throw new Error("must not navigate"); },
  });
  assert.equal(math.length, 0);
  assert.equal(el.querySelector("code.md-code")?.textContent, "$x$ node:KNOWN");
  assert.equal(el.querySelector("pre.md-fence")?.textContent, "$x$ *y* [known](node:KNOWN)\n");
  assert.equal(el.querySelectorAll("a,em").length, 0);
});

test("Mathematica context marks do not steal a later inline code delimiter", () => {
  const { el } = reader('Needs["FCLoop`"] and Global`x; run `integrate`.');
  assert.equal(el.querySelector("code")?.textContent, "integrate");
  assert.equal(el.textContent, 'Needs["FCLoop`"] and Global`x; run integrate.');
});

test("complete fields retain unmatched delimiters while truncated previews remain tolerant", () => {
  const { el, math } = reader(String.raw`Costs $5; unfinished \[x.`);
  assert.equal(el.textContent, String.raw`Costs $5; unfinished \[x.`);
  assert.equal(math.length, 0);
  assert.equal(reader("prefix $x", { orphanTolerant: true }).math[0].tex, "x");
});

test("explicit captions preserve authored words, emphasis and mathematics", () => {
  const opened: string[] = [];
  const { dom, el, math } = reader("Use [Feynman **radiative** data $F_{uA}$](node:FEYNMAN_RADIATIVE_DATA).", {
    resolveReference: (target) => target === "node:FEYNMAN_RADIATIVE_DATA" ? "FEYNMAN_RADIATIVE_DATA" : null,
    onReference: (label) => opened.push(label),
  });
  const link = el.querySelector<HTMLAnchorElement>("a")!;
  assert.equal(link.textContent, "Feynman radiative data F_{uA}");
  assert.equal(link.querySelector("strong")?.textContent, "radiative");
  assert.equal(link.dataset.opReference, "FEYNMAN_RADIATIVE_DATA");
  assert.equal(link.title, "FEYNMAN_RADIATIVE_DATA");
  assert.deepEqual(math, [{ tex: "F_{uA}", display: false }]);
  let parentClicks = 0;
  el.addEventListener("click", () => parentClicks++);
  const event = new dom.window.MouseEvent("click", { bubbles: true, cancelable: true });
  link.querySelector("strong")!.dispatchEvent(event);
  assert.equal(event.defaultPrevented, true);
  assert.equal(parentClicks, 0);
  assert.deepEqual(opened, ["FEYNMAN_RADIATIVE_DATA"]);
});

test("unknown or malformed graph destinations remain ordinary literal source", () => {
  const source = "[unknown](node:MISSING) [wrong](node:mixed_Case) [stage](draft:MISSING)";
  const { el } = reader(source, { resolveReference: () => null, onReference() {} });
  assert.equal(el.textContent, source);
  assert.equal(el.querySelector("a"), null);
});

test("a known prefix never makes a malformed reference resolve", () => {
  const source = '[bad](node:KNOWN-extra) node:KNOWN/part node:KNOWN-extra [bad](draft:KNOWN/other) '
    + '[bad](node:KNOWN(extra)) [bad](node:KNOWN "title") ![image](node:KNOWN) [unfinished](node:KNOWN';
  const { el } = reader(source, {
    resolveReference: (target) => target === "node:KNOWN" ? "KNOWN" : null,
    onReference() {},
  });
  assert.equal(el.textContent, source);
  assert.equal(el.querySelector("a"), null);
});

test("bare namespaced references resolve only complete tokens outside math and code", () => {
  const { el } = reader("node:KNOWN, draft:STAGE. KNOWN pre_node:KNOWN node:KNOWN_extra $node:KNOWN$ `node:KNOWN`", {
    resolveReference: (target) => ["node:KNOWN", "draft:STAGE"].includes(target) ? referenceLabel(target) : null,
    onReference() {},
  });
  assert.deepEqual(Array.from(el.querySelectorAll("a"), (a) => a.textContent), ["node:KNOWN", "draft:STAGE"]);
});

test("reader never creates executable HTML, external links or image requests", () => {
  const { el } = reader('<img src=x onerror="alert(1)">\n\n[click](javascript:alert(1)) ![image](https://example.org/a.png) [external](https://example.org)', {
    resolveReference: referenceLabel, onReference() {},
  });
  assert.equal(el.querySelector("img,script,a,iframe"), null);
  assert.ok(el.textContent!.includes('<img src=x onerror="alert(1)">'));
});

test("reader only maps node: links to bare backend labels; draft: remains intact", () => {
  assert.equal(referenceLabel("node:2_LOOP_INTEGRALS"), "2_LOOP_INTEGRALS");
  assert.equal(referenceLabel("draft:TENSOR_BASIS"), "draft:TENSOR_BASIS");
  for (const invalid of ["LABEL", "target:LABEL", "node:lower", "node:X/Y", "node:X_", "node:X__Y"]) {
    assert.equal(referenceLabel(invalid), null);
  }
});

test("literature captions open exact catalog citations and unknown papers stay literal", () => {
  const opened: string[] = [];
  const citation = "Sahoo:2018lxl:main.tex:120:eq:2:3";
  const { dom, el } = reader(`[Sahoo **2018**](Sahoo:2018lxl), [equation](${citation}), [missing](Other:2020).`, {
    literatureKeys: new Set(["Sahoo:2018lxl"]), onLiterature: (target) => opened.push(target),
  });
  const links = el.querySelectorAll<HTMLAnchorElement>("a[data-op-literature]");
  assert.equal(links.length, 2);
  assert.equal(links[0].textContent, "Sahoo 2018");
  assert.equal(links[0].getAttribute("href"), "#");
  assert.equal(links[1].title, citation);
  let edits = 0;
  el.addEventListener("click", () => edits++);
  for (const link of links) link.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true, cancelable: true }));
  assert.deepEqual(opened, ["Sahoo:2018lxl", citation]);
  assert.equal(edits, 0);
  assert.ok(el.textContent!.includes("[missing](Other:2020)"));
});
