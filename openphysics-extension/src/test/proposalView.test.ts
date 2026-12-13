import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import { JSDOM } from "jsdom";

import {
  DiffLine,
  diffLines,
  diffListItems,
  groupDiffBlocks,
  proposalCard,
  proposalPanelClientScript,
  proposedFields,
  rationaleSummary,
  STALE_BANNER_TEXT,
} from "../proposalView";
import { installKatexStub, mathSources } from "./katexStub";
import { installSmartFieldRuntime } from "./smartFieldRuntime";
import { renderTexInto } from "../webview/graph/tex";
import type { NodeEditProposal } from "../types";
import {
  ACCEPT_CLEAR_LABEL,
  ACCEPT_CLEAR_TITLE,
  ACCEPT_TITLE,
  changedFieldNames,
  LandedFlag,
  landedFlag,
  ProposalClearing,
  proposalLandedLine,
} from "../proposalView";

/** `- old` / `+ new` / two-space context, the way the panel paints them. */
function render(lines: readonly DiffLine[]): string[] {
  const marker = { context: "  ", del: "- ", add: "+ " } as const;
  return lines.map((line) => marker[line.kind] + line.text);
}

function proposal(over: Partial<NodeEditProposal> = {}): NodeEditProposal {
  return {
    id: 7,
    subject_kind: "node",
    subject: "SCHWARZSCHILD_HORIZON_AREA",
    subject_label_snapshot: "SCHWARZSCHILD_HORIZON_AREA",
    proposer: "Curator",
    rationale: "The area formula drops the factor of 4.",
    created_at: "2026-08-31T10:00:00Z",
    stale: false,
    proposed: { content: "A = 16 \\pi M^2" },
    current: { content: "A = 4 \\pi M^2" },
    ...over,
  };
}

describe("the proposal line diff", () => {
  it("reports nothing for identical text", () => {
    assert.deepEqual(render(diffLines("a\nb\nc", "a\nb\nc")), ["  a", "  b", "  c"]);
    assert.equal(
      diffLines("a\nb", "a\nb").every((line) => line.kind === "context"),
      true,
    );
  });

  it("treats an empty old side as a pure insert", () => {
    assert.deepEqual(render(diffLines("", "one\ntwo")), ["+ one", "+ two"]);
  });

  it("treats an empty new side as a pure delete", () => {
    assert.deepEqual(render(diffLines("one\ntwo", "")), ["- one", "- two"]);
  });

  it("is empty when both sides are empty", () => {
    assert.deepEqual(diffLines("", ""), []);
  });

  it("keeps the surrounding lines as context on an insert", () => {
    assert.deepEqual(render(diffLines("a\nc", "a\nb\nc")), ["  a", "+ b", "  c"]);
  });

  it("keeps the surrounding lines as context on a delete", () => {
    assert.deepEqual(render(diffLines("a\nb\nc", "a\nc")), ["  a", "- b", "  c"]);
  });

  it("puts the deletion before the insertion on a replaced line", () => {
    assert.deepEqual(render(diffLines("a\nX\nc", "a\nY\nc")), ["  a", "- X", "+ Y", "  c"]);
  });

  it("interleaves runs without losing a line from either side", () => {
    const before = "a\nb\nc\nd\ne";
    const after = "a\nB\nc\nD\ne\nf";
    const lines = diffLines(before, after);
    assert.deepEqual(render(lines), [
      "  a",
      "- b",
      "+ B",
      "  c",
      "- d",
      "+ D",
      "  e",
      "+ f",
    ]);
    // Every original line is accounted for, and every new one too.
    assert.deepEqual(
      lines.filter((l) => l.kind !== "add").map((l) => l.text),
      before.split("\n"),
    );
    assert.deepEqual(
      lines.filter((l) => l.kind !== "del").map((l) => l.text),
      after.split("\n"),
    );
  });

  it("handles CRLF input without leaving carriage returns in the output", () => {
    assert.deepEqual(render(diffLines("a\r\nb", "a\r\nc")), ["  a", "- b", "+ c"]);
  });
});

describe("the proposal list diff", () => {
  it("reports removals and additions, each in its own list's order", () => {
    assert.deepEqual(diffListItems(["a", "b", "c"], ["c", "d", "a"]), {
      removed: ["b"],
      added: ["d"],
    });
  });

  it("reports nothing when the membership is unchanged", () => {
    assert.deepEqual(diffListItems(["a", "b"], ["b", "a"]), { removed: [], added: [] });
  });

  it("handles an empty side each way", () => {
    assert.deepEqual(diffListItems([], ["a"]), { removed: [], added: ["a"] });
    assert.deepEqual(diffListItems(["a"], []), { removed: ["a"], added: [] });
  });
});

/** Stand the shipped client runtime up in jsdom and hand it the cards the host
 *  would post, so the assertions read the DOM the panel really builds.
 *  `katex` decides whether a KaTeX stand-in is installed: without one the
 *  renderer degrades to literal text, which is what most of these assert. */
function mountCards(
  proposals: readonly unknown[],
  options: { katex?: boolean; focusId?: number } = {},
): { doc: Document; posted: Array<Record<string, unknown>>; deliver: (data: unknown) => void } {
  const dom = new JSDOM('<!doctype html><html><body><div id="content"></div></body></html>', {
    runScripts: "outside-only",
  });
  const posted: Array<Record<string, unknown>> = [];
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: (m: unknown) => posted.push({ ...(m as Record<string, unknown>) }),
  });
  installSmartFieldRuntime(dom);
  if (options.katex) {
    installKatexStub(dom);
  }
  dom.window.eval(proposalPanelClientScript());
  const deliver = (data: unknown): void => {
    dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data }));
  };
  posted.length = 0;
  deliver({
    type: "proposals",
    proposals,
    ...(options.focusId === undefined ? {} : { focusId: options.focusId }),
  });
  return { doc: dom.window.document, posted, deliver };
}

/** One proposal's card, mounted. */
function mount(over: Partial<NodeEditProposal> = {}, options: { katex?: boolean } = {}): Document {
  return mountCards([proposalCard(proposal(over))], options).doc;
}

/** Each diff block as `<marker><text>`, the way the card paints it. */
function blocks(doc: Document): string[] {
  return [...doc.querySelectorAll(".diff-block")].map(
    (el) =>
      el.querySelector(".diff-marker")!.textContent! + el.querySelector(".diff-text")!.textContent!,
  );
}

describe("the proposal diff blocks", () => {
  it("joins consecutive lines of one kind into one block", () => {
    assert.deepEqual(groupDiffBlocks(diffLines("a\nb\nc", "x\ny")), [
      { kind: "del", text: "a\nb\nc" },
      { kind: "add", text: "x\ny" },
    ]);
  });

  it("starts a new block at every kind change", () => {
    assert.deepEqual(groupDiffBlocks(diffLines("a\nX\nc", "a\nY\nc")), [
      { kind: "context", text: "a" },
      { kind: "del", text: "X" },
      { kind: "add", text: "Y" },
      { kind: "context", text: "c" },
    ]);
  });

  it("is empty for no lines", () => {
    assert.deepEqual(groupDiffBlocks([]), []);
  });

  it("keeps a display span wholly inside an added hunk in one block", () => {
    const lines = diffLines("", "$$\n  E = mc^2\n$$");
    assert.deepEqual(groupDiffBlocks(lines), [{ kind: "add", text: "$$\n  E = mc^2\n$$" }]);
  });

  it("splits a display span the diff cut across a deletion and an addition", () => {
    // The opener survives as context, the body is replaced: the span's two
    // halves land in different blocks, which is what makes them literal.
    const grouped = groupDiffBlocks(diffLines("$$\n  E = m\n$$", "$$\n  E = mc^2\n$$"));
    assert.deepEqual(grouped, [
      { kind: "context", text: "$$" },
      { kind: "del", text: "  E = m" },
      { kind: "add", text: "  E = mc^2" },
      { kind: "context", text: "$$" },
    ]);
  });
});

describe("the proposal card", () => {
  it("carries the subject, kind, proposer, created_at, and rationale", () => {
    const doc = mount();
    assert.equal(
      doc.querySelector(".proposal-subject")!.textContent,
      "SCHWARZSCHILD_HORIZON_AREA",
    );
    assert.equal(doc.querySelector(".proposal-head .chip")!.textContent, "node");
    const meta = doc.querySelector(".proposal-meta")!.textContent!;
    assert.match(meta, /Curator/);
    assert.match(meta, /2026-08-31T10:00:00Z/);
    assert.match(
      doc.querySelector(".proposal-rationale")!.textContent!,
      /drops the factor of 4/,
    );
  });

  it("diffs content as marked del/add blocks", () => {
    assert.deepEqual(blocks(mount()), ["-A = 4 \\pi M^2", "+A = 16 \\pi M^2"]);
  });

  it("diffs a list field as removed rows then added rows", () => {
    const doc = mount({
      proposed: { dependencies: ["A", "C"] },
      current: { dependencies: ["A", "B"] },
    });
    assert.deepEqual(blocks(doc), ["-B", "+C"]);
    assert.equal(doc.querySelector(".rail")!.textContent, "dependencies");
  });

  it("diffs description as a single del/add pair", () => {
    const doc = mount({
      proposed: { description: "new blurb" },
      current: { description: "old blurb" },
    });
    assert.deepEqual(blocks(doc), ["-old blurb", "+new blurb"]);
  });

  it("renders one field block per proposed field, in the declared order", () => {
    const subject = proposal({
      proposed: { assumptions: ["a"], content: "x", description: "d" },
      current: { assumptions: [], content: "", description: "" },
    });
    assert.deepEqual(proposedFields(subject), ["content", "description", "assumptions"]);
    const doc = mountCards([proposalCard(subject)]).doc;
    assert.deepEqual(
      [...doc.querySelectorAll(".rail")].map((el) => el.textContent),
      ["content", "description", "assumptions"],
    );
  });

  it("offers Accept and Reject, with Accept live on a fresh proposal", () => {
    const doc = mount();
    const accept = doc.querySelector<HTMLButtonElement>('[data-proposal-act="accept"]')!;
    const reject = doc.querySelector<HTMLButtonElement>('[data-proposal-act="reject"]')!;
    assert.equal(accept.disabled, false);
    assert.equal(accept.textContent, "Accept");
    assert.equal(reject.textContent, "Reject…");
    assert.equal(doc.querySelector(".proposal-stale"), null);
  });

  it("warns and disables Accept on a stale proposal", () => {
    const doc = mount({ stale: true });
    assert.equal(doc.querySelector(".proposal-stale")!.textContent, `⚠ ${STALE_BANNER_TEXT}`);
    assert.equal(
      doc.querySelector<HTMLButtonElement>('[data-proposal-act="accept"]')!.disabled,
      true,
    );
    // Reject stays live: a proposal against moved text is exactly the one to clear.
    assert.equal(
      doc.querySelector<HTMLButtonElement>('[data-proposal-act="reject"]')!.disabled,
      false,
    );
  });

  it("names a prenode subject by kind and shows the live handle when it moved", () => {
    const doc = mount({
      subject_kind: "prenode",
      subject: "draft:9f2",
      subject_label_snapshot: "draft:9f2 (round 2)",
    });
    const chips = [...doc.querySelectorAll(".proposal-head .chip")].map((el) => el.textContent);
    assert.deepEqual(chips, ["prenode", "now draft:9f2"]);
  });

  it("keeps subject and rationale as text rather than letting them become markup", () => {
    const doc = mount({ subject_label_snapshot: "<b>X</b>", rationale: "<img src=x onerror=1>" });
    assert.equal(doc.querySelectorAll("#content b, #content img").length, 0);
    assert.equal(doc.querySelector(".proposal-subject")!.textContent, "<b>X</b>");
    assert.equal(doc.querySelector(".proposal-rationale")!.textContent, "<img src=x onerror=1>");
  });

  it("says so when a proposal names no fields, and when nothing is pending", () => {
    assert.match(
      mount({ proposed: {}, current: {} }).querySelector(".muted")!.textContent!,
      /This proposal names no fields\./,
    );
    assert.match(
      mountCards([]).doc.querySelector(".muted")!.textContent!,
      /No proposals are waiting on you\./,
    );
  });
});

describe("the proposal card's rendering", () => {
  it("renders the rationale's math", () => {
    const doc = mount({ rationale: "the $g_{\\mu\\nu}$ sign is wrong" }, { katex: true });
    assert.deepEqual(mathSources(doc.querySelector(".proposal-rationale")!), ["g_{\\mu\\nu}"]);
  });

  it("renders a display span that sits wholly inside one block", () => {
    const doc = mount(
      { current: { content: "" }, proposed: { content: "$$\n  E = mc^2\n$$" } },
      { katex: true },
    );
    assert.deepEqual(mathSources(doc), ["\n  E = mc^2\n"]);
  });

  it("keeps a changed display equation intact on both sides", () => {
    const doc = mount(
      { current: { content: "$$\n  E = m\n$$" }, proposed: { content: "$$\n  E = mc^2\n$$" } },
      { katex: true },
    );
    assert.deepEqual(mathSources(doc), ["\n  E = m\n", "\n  E = mc^2\n"]);
    assert.equal(doc.querySelectorAll('.diff-change .op-katex-stub').length, 2);
    assert.equal(doc.querySelectorAll('div.diff-change > div.op-katex-stub').length, 2);
  });
});

describe("proposal inline highlighting", () => {
  function highlights(doc: Document, kind: "add" | "del"): string[] {
    return [...doc.querySelectorAll(`.diff-block.${kind} .diff-change`)].map((el) => el.textContent!);
  }
  function edit(before: string, after: string, katex = false): Document {
    return mount({ current: { content: before }, proposed: { content: after } }, { katex });
  }

  it("finds several small changes in a long paragraph despite an early insertion", () => {
    const tail = "The rest of this long paragraph remains identical. ".repeat(30);
    const before = "The coefficient is 16 and the exponent is 2. " + tail;
    const after = "Here, the coefficient is 32 and the exponent is 3. " + tail;
    const doc = edit(before, after);
    assert.deepEqual(blocks(doc), ["-" + before, "+" + after]);
    assert.equal(highlights(doc, "del").join(""), "The162");
    assert.equal(highlights(doc, "add").join("").replace(/\s/g, ""), "Here,the323");
    assert.ok(highlights(doc, "add").every((text) => !text.includes("remains identical")));
  });

  it("refines within a word and preserves whitespace-only edits", () => {
    const doc = edit("These masses are  stable.", "These mass are stable.");
    assert.deepEqual(highlights(doc, "del"), ["es", " "]);
    assert.deepEqual(highlights(doc, "add"), []);
    assert.deepEqual(blocks(doc), ["-These masses are  stable.", "+These mass are stable."]);
  });

  it("aligns a replacement region with unequal line counts", () => {
    const doc = edit("start\nThe first coefficient is 16.\nThe second is 2.\nend",
      "start\nAn inserted line.\nThe first coefficient is 32.\nThe second is 3.\nend");
    assert.equal(highlights(doc, "del").join(""), "162");
    assert.equal(highlights(doc, "add").join(""), "An inserted line.\n323");
    assert.equal(doc.querySelectorAll('.diff-block.context .diff-change').length, 0);
  });

  it("preserves Unicode code points and their UTF-16 offsets", () => {
    const doc = edit("α 😀 mass² stays", "β 😃 mass³ stays");
    assert.deepEqual(highlights(doc, "del"), ["α", "😀", "²"]);
    assert.deepEqual(highlights(doc, "add"), ["β", "😃", "³"]);
    assert.deepEqual(blocks(doc), ["-α 😀 mass² stays", "+β 😃 mass³ stays"]);
  });

  it("retains bold, italic, and inline code while highlighting their contents", () => {
    const doc = edit("**mass** and *charge* with `x=16`", "**masses** and *charges* with `x=32`");
    assert.equal(doc.querySelector('.add strong .diff-change')!.textContent, "es");
    assert.equal(doc.querySelector('.add em .diff-change')!.textContent, "s");
    assert.equal(doc.querySelector('.del code .diff-change')!.textContent, "16");
    assert.equal(doc.querySelector('.add code .diff-change')!.textContent, "32");
    assert.deepEqual(blocks(doc), ["-mass and charge with x=16", "+masses and charges with x=32"]);
  });

  it("makes a change to formatting alone visible", () => {
    const doc = edit("a **mass** remains", "a *mass* remains");
    assert.deepEqual(highlights(doc, "del"), ["mass"]);
    assert.deepEqual(highlights(doc, "add"), ["mass"]);
    assert.ok(doc.querySelector('.del strong'));
    assert.ok(doc.querySelector('.add em'));
  });

  it("renders unchanged equations without highlighting them when adjacent prose changes", () => {
    const doc = edit("The mass $m$ is 16 and \\(x\\) stays.", "The mass $m$ is 32 and \\(x\\) stays.", true);
    assert.deepEqual(mathSources(doc), ["m", "x", "m", "x"]);
    assert.deepEqual(highlights(doc, "del"), ["16"]);
    assert.deepEqual(highlights(doc, "add"), ["32"]);
  });

  it("does not extend an equation-and-prose replacement into unchanged surrounding text", () => {
    const doc = edit("prefix $a$ old tail", "prefix $b$ new tail", true);
    assert.equal(highlights(doc, "del").join(""), "aold");
    assert.equal(highlights(doc, "add").join(""), "bnew");
    assert.deepEqual(blocks(doc), ["-prefix a old tail", "+prefix b new tail"]);
  });

  for (const [open, close] of [["$", "$"], ["$$", "$$"], ["\\(", "\\)"], ["\\[", "\\]"]]) {
    it(`highlights a changed ${open} equation as a whole`, () => {
      const doc = edit(`before ${open}x=16${close} after`, `before ${open}x=32${close} after`, true);
      assert.deepEqual(mathSources(doc), ["x=16", "x=32"]);
      assert.equal(doc.querySelectorAll('.diff-change .op-katex-stub').length, 2);
      assert.deepEqual(highlights(doc, "del"), ["x=16"]);
      assert.deepEqual(highlights(doc, "add"), ["x=32"]);
    });
  }

  it("preserves an inline-delimited equation spanning physical lines", () => {
    const doc = edit("prefix $a\n+ b$ suffix", "prefix $a\n+ c$ suffix", true);
    assert.deepEqual(mathSources(doc), ["a\n+ b", "a\n+ c"]);
    assert.equal(doc.querySelectorAll('.diff-block').length, 2);
  });

  it("keeps fences intact and never interprets their contents as math", () => {
    const doc = edit("intro\n```\nx = $5 + $9\n```\nend", "intro\n```\nx = $6 + $9\n```\nend", true);
    assert.deepEqual(mathSources(doc), []);
    assert.deepEqual([...doc.querySelectorAll('pre.md-fence')].map((el) => el.textContent),
      ["x = $5 + $9", "x = $6 + $9"]);
    assert.deepEqual(highlights(doc, "del"), ["x = $5 + $9"]);
    assert.deepEqual(highlights(doc, "add"), ["x = $6 + $9"]);
  });

  it("retains escaped dollars, unmatched delimiters, and literal HTML", () => {
    const doc = edit("\\$5 and $unclosed <b>old</b>", "\\$6 and $unclosed <b>new</b>", true);
    assert.deepEqual(mathSources(doc), []);
    assert.equal(doc.querySelector('.diff-text b'), null);
    assert.deepEqual(blocks(doc), ["-\\$5 and $unclosed <b>old</b>", "+\\$6 and $unclosed <b>new</b>"]);
  });

  it("leaves pure insertions and deletions as ordinary colored blocks", () => {
    for (const doc of [edit("", "new text"), edit("old text", "")]) {
      assert.equal(doc.querySelectorAll('.diff-change').length, 0);
    }
  });

  it("preserves the shared renderer's output for unchanged formatted content", () => {
    for (const source of [
      "**both** and *one* with `x*y`",
      "**a `b` c** and Global`x",
      "text $a \\$ b$ and \\(c\\)",
      "prefix $unclosed and \\(literal\\)",
      "\\\\(literal\\\\) and \\$5",
      "before\n  ```python\n  x = $5 + $9\n  ```\nafter",
      "````\n```\ninner\n```\n````\n",
      "$$\nx = 1\n$$\nthen \\[y = 2\\]",
      "a\r\nb\r\n",
    ]) {
      const doc = edit(source, source);
      const expected = doc.createElement("div");
      renderTexInto(expected, source.replace(/\r\n/g, "\n"), null, { orphanTolerant: false });
      const actual = doc.querySelector('.diff-text')!;
      assert.equal(actual.textContent, expected.textContent, source);
      for (const selector of ['strong', 'em', 'code', 'pre']) {
        assert.deepEqual([...actual.querySelectorAll(selector)].map((el) => el.textContent),
          [...expected.querySelectorAll(selector)].map((el) => el.textContent), source);
      }
      assert.equal(actual.querySelectorAll('.diff-change').length, 0);
    }
  });
});

describe("rationaleSummary", () => {
  it("takes the first non-blank line", () => {
    assert.equal(rationaleSummary("\n\n  the reason  \nmore"), "the reason");
  });

  it("is empty for an empty rationale", () => {
    assert.equal(rationaleSummary(""), "");
  });
});

describe("the proposal panel runtime", () => {
  function setup() {
    const dom = new JSDOM('<!doctype html><html><body><div id="content"></div></body></html>', {
      runScripts: "outside-only",
    });
    const posted: Array<Record<string, unknown>> = [];
    (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
      postMessage: (m: unknown) => posted.push({ ...(m as Record<string, unknown>) }),
    });
    dom.window.eval(proposalPanelClientScript());
    const deliver = (data: unknown): void => {
      dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data }));
    };
    return { dom, doc: dom.window.document, posted, deliver };
  }

  it("boots with the ready handshake", () => {
    const { posted } = setup();
    assert.deepEqual(posted, [{ type: "ready" }]);
  });

  it("posts accept and reject with the numeric proposal id", () => {
    const { doc, posted, deliver } = setup();
    deliver({ type: "proposals", proposals: [proposalCard(proposal())] });
    posted.length = 0;
    doc.querySelector<HTMLButtonElement>('[data-proposal-act="reject"]')!.click();
    assert.deepEqual(posted, [{ type: "reject", id: 7 }]);
  });

  it("paints a refusal in the card that raised it, and clears it on the next press", () => {
    const { doc, deliver } = setup();
    deliver({ type: "proposals", proposals: [proposalCard(proposal())] });
    deliver({ type: "proposal-error", id: 7, message: "the subject moved" });
    const error = doc.querySelector('[data-proposal-error="7"]')!;
    assert.equal(error.textContent, "the subject moved");

    doc.querySelector<HTMLButtonElement>('[data-proposal-act="reject"]')!.click();
    assert.equal(error.textContent, "");
  });

  it("degrades to literal text with no smart-field runtime loaded", () => {
    const { doc, deliver } = setup();
    deliver({
      type: "proposals",
      proposals: [proposalCard(proposal({ rationale: "the $g$ sign" }))],
    });
    assert.equal(doc.querySelector(".proposal-rationale")!.textContent, "the $g$ sign");
  });
});

/** The card's buttons as `[act, label, hover, disabled]`. */
function buttons(doc: Document, id = 7): Array<[string | null, string | null, string, boolean]> {
  return [...doc.querySelectorAll<HTMLButtonElement>(`[data-proposal="${id}"] [data-proposal-act]`)].map(
    (button) => [button.getAttribute("data-proposal-act"), button.textContent, button.title, button.disabled],
  );
}

describe("a proposal on a node flagged in its own right", () => {
  it("shows the flag's reason above the buttons and offers the combined accept beside Accept", () => {
    const doc = mount({ subject_flag: "direct", subject_flag_reason: "sign error in (3)", subject_flag_token: "painted" });
    const flag = doc.querySelector(".proposal-flag")!;
    assert.equal(flag.textContent, "Flagged: sign error in (3)");
    const card = doc.querySelector("[data-proposal]")!;
    const order = [...card.children];
    assert.ok(order.indexOf(flag) >= 0 && order.indexOf(flag) < order.indexOf(card.querySelector(".actions")!));
    assert.deepEqual(buttons(doc), [
      ["accept", "Accept", ACCEPT_TITLE, false],
      ["accept-clear", "Accept and clear own flag", "Accept this edit and clear the node’s own flag", false],
      ["reject", "Reject…", "Discard this proposal", false],
    ]);
    assert.equal(ACCEPT_CLEAR_LABEL, "Accept and clear own flag");
    assert.equal(ACCEPT_CLEAR_TITLE, "Accept this edit and clear the node’s own flag");
  });

  it("marks a legacy inherited proposal and offers regular acceptance", () => {
    const doc = mount({ subject_flag: "inherited", subject_flag_reason: null });
    assert.equal(doc.querySelector(".proposal-flag")?.textContent, "Inherited flag");
    assert.deepEqual(buttons(doc).map(([act]) => act), ["accept", "reject"]);
  });

  it("offers neither the line nor the combined accept for an unflagged entry", () => {
    const cases: Array<Partial<NodeEditProposal>> = [
      { subject_flag: null, subject_flag_reason: null },
      {},
    ];
    for (const over of cases) {
      const doc = mount(over);
      assert.equal(doc.querySelector(".proposal-flag"), null, JSON.stringify(over));
      assert.deepEqual(
        buttons(doc).map(([act]) => act),
        ["accept", "reject"],
        JSON.stringify(over),
      );
    }
  });

  it("shows a legacy own flag without offering an unusable combined accept", () => {
    const doc = mount({ subject_flag: "direct", subject_flag_reason: null });
    assert.equal(doc.querySelector(".proposal-flag")?.textContent, "Flagged");
    assert.deepEqual(buttons(doc).map(([act]) => act), ["accept", "reject"]);
  });

  it("disables both accepting buttons on a stale card, under the hover Accept shows there", () => {
    const doc = mount({ stale: true, subject_flag: "direct", subject_flag_reason: "r", subject_flag_token: "painted" });
    assert.deepEqual(buttons(doc), [
      ["accept", "Accept", STALE_BANNER_TEXT, true],
      ["accept-clear", "Accept and clear own flag", STALE_BANNER_TEXT, true],
      ["reject", "Reject…", "Discard this proposal", false],
    ]);
  });

  it("posts the token displayed by the pressed accept-clear button", () => {
    const { doc, posted } = mountCards([
      proposalCard(proposal({ subject_flag: "direct", subject_flag_reason: "r", subject_flag_token: "painted" })),
    ]);
    posted.length = 0;
    doc.querySelector<HTMLButtonElement>('[data-proposal-act="accept-clear"]')!.click();
    assert.deepEqual(posted, [{ type: "accept-clear", id: 7, flag_token: "painted" }]);
  });

  it("shows a proposal subject's own reason alongside its inherited source", () => {
    const over = { subject_flag: "direct", subject_flag_reason: "factor", subject_flag_token: "painted",
      subject_flag_inherited_from: "TIP" } as const;
    const { doc, posted } = mountCards([proposalCard(proposal(over))]);
    assert.match(doc.querySelector(".proposal-flag")!.textContent!, /Flagged: factor/);
    doc.querySelector<HTMLButtonElement>('[data-flag-source="TIP"]')!.click();
    assert.deepEqual(posted.at(-1), { type: "open-flag-source", label: "TIP" });
    assert.ok(doc.querySelector('[data-proposal-act="accept-clear"]'));
  });

  it("shows a reason and a rationale holding markup as text", () => {
    const doc = mount({
      rationale: "<img src=x onerror=1>",
      subject_flag: "direct",
      subject_flag_reason: "<b>bold</b> claim",
    });
    assert.equal(doc.querySelectorAll("#content b, #content img").length, 0);
    assert.equal(doc.querySelector(".proposal-flag")!.textContent, "Flagged: <b>bold</b> claim");
    assert.equal(doc.querySelector(".proposal-rationale")!.textContent, "<img src=x onerror=1>");
  });
});

describe("a card's buttons around a press", () => {
  const flagged = () => proposalCard(proposal({ subject_flag: "direct", subject_flag_reason: "r", subject_flag_token: "painted" }));
  const disabled = (doc: Document) => buttons(doc).map(([, , , off]) => off);

  for (const act of ["accept", "accept-clear", "reject"]) {
    it(`disables every button of the card at a press of ${act}`, () => {
      const { doc } = mountCards([flagged()]);
      doc.querySelector<HTMLButtonElement>(`[data-proposal-act="${act}"]`)!.click();
      assert.deepEqual(disabled(doc), [true, true, true]);
    });
  }

  it("makes them live again at a refusal", () => {
    const { doc, deliver } = mountCards([flagged()]);
    doc.querySelector<HTMLButtonElement>('[data-proposal-act="accept"]')!.click();
    deliver({ type: "proposal-error", id: 7, message: "Could not accept the proposal." });
    assert.deepEqual(disabled(doc), [false, false, false]);
  });

  it("makes them live again at the next list", () => {
    const { doc, deliver } = mountCards([flagged()]);
    doc.querySelector<HTMLButtonElement>('[data-proposal-act="reject"]')!.click();
    deliver({ type: "proposals", proposals: [flagged()] });
    assert.deepEqual(disabled(doc), [false, false, false]);
  });

  it("makes them live again at the line on what landed", () => {
    const { doc, deliver } = mountCards([flagged()]);
    doc.querySelector<HTMLButtonElement>('[data-proposal-act="accept"]')!.click();
    deliver({ type: "proposal-landed", id: 7, line: "Accepted the edit to «X»." });
    assert.deepEqual(disabled(doc), [false, false, false]);
  });

  it("keeps a stale card's accepting buttons disabled after a refusal", () => {
    const stale = proposalCard(proposal({ stale: true, subject_flag: "direct", subject_flag_reason: "r", subject_flag_token: "painted" }));
    const { doc, deliver } = mountCards([stale]);
    doc.querySelector<HTMLButtonElement>('[data-proposal-act="reject"]')!.click();
    assert.deepEqual(disabled(doc), [true, true, true]);
    deliver({ type: "proposal-error", id: 7, message: "Could not reject the proposal." });
    assert.deepEqual(disabled(doc), [true, true, false]);
  });
});

describe("the line on what landed", () => {
  function bare() {
    const dom = new JSDOM('<!doctype html><html><body><div id="content"></div></body></html>', {
      runScripts: "outside-only",
    });
    (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({ postMessage: () => undefined });
    dom.window.eval(proposalPanelClientScript());
    const deliver = (data: unknown): void => {
      dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data }));
    };
    return { doc: dom.window.document, deliver };
  }

  it("has an element of its own the script makes empty, above the content and outside it", () => {
    const { doc } = bare();
    const line = doc.querySelector('[role="status"]')!;
    assert.ok(line, "the script made the line's element");
    assert.equal(line.textContent, "");
    assert.equal(line.classList.contains("muted"), false);
    assert.equal(doc.getElementById("content")!.contains(line), false);
    assert.equal(line.nextElementSibling, doc.getElementById("content"));
  });

  it("stands through a later list, above the empty queue's sentence, and goes at the next press", () => {
    const { doc, deliver } = bare();
    deliver({ type: "proposals", proposals: [proposalCard(proposal())] });
    deliver({ type: "proposal-landed", id: 7, line: "Accepted the edit to «A» (content)." });
    const line = doc.querySelector('[role="status"]')!;
    assert.equal(line.textContent, "Accepted the edit to «A» (content).");

    deliver({ type: "proposals", proposals: [] });
    assert.equal(line.textContent, "Accepted the edit to «A» (content).");
    const empty = doc.querySelector(".muted")!;
    assert.match(empty.textContent!, /No proposals are waiting on you\./);
    assert.ok(line.compareDocumentPosition(empty) & 4, "the line stands above the empty queue's sentence");

    deliver({ type: "proposals", proposals: [proposalCard(proposal())] });
    doc.querySelector<HTMLButtonElement>('[data-proposal-act="reject"]')!.click();
    assert.equal(line.textContent, "");
  });

  it("shows a line holding markup as text", () => {
    const { doc, deliver } = bare();
    deliver({ type: "proposal-landed", id: 7, line: "Accepted the edit to «<b>X</b>»." });
    assert.equal(doc.querySelectorAll("b").length, 0);
    assert.equal(doc.querySelector('[role="status"]')!.textContent, "Accepted the edit to «<b>X</b>».");
  });
});

describe("what the line names", () => {
  it("names the fields the card shows as changed, in its order, as the rail names them", () => {
    const card = proposalCard(
      proposal({
        proposed: {
          assumptions: ["b", "a"],
          variables_introduced: ["x", "y"],
          content: "same",
          description: "new",
        },
        current: {
          assumptions: ["a", "b"],
          variables_introduced: ["x"],
          content: "same",
          description: "old",
        },
      }),
    );
    assert.deepEqual(changedFieldNames(card), ["description", "variables introduced"]);
  });

  it("reads each of its forms", () => {
    assert.equal(proposalLandedLine("X", ["content", "description"], null), "Accepted the edit to «X» (content, description).");
    assert.equal(proposalLandedLine("X", [], null), "Accepted the edit to «X».");
    assert.equal(proposalLandedLine("X", ["content"], "still"), "Accepted the edit to «X» (content). The node is still flagged.");
    assert.equal(proposalLandedLine("X", ["dependencies"], "now"), "Accepted the edit to «X» (dependencies). The node is now flagged.");
    const clear: ProposalClearing = { outcome: "cleared", flag_inherited_from: null, released: [], unflagged: [], reopened: [] };
    assert.equal(proposalLandedLine("X", ["content"], clear), "Accepted the edit to «X» (content). Its own flag is cleared.");
    assert.equal(
      proposalLandedLine("X", ["content"], { ...clear, outcome: "noop" }),
      "Accepted the edit to «X» (content). The node had no own flag to clear.",
    );
    assert.equal(proposalLandedLine("X", [], "still"), "Accepted the edit to «X». The node is still flagged.");
  });
});

describe("the flag's sentence in the line on what landed", () => {
  type Node = { status: string; flagged: boolean } | undefined;
  const flagged: Node = { status: "provisional", flagged: true };
  const unflagged: Node = { status: "provisional", flagged: false };
  const done: ProposalClearing = { outcome: "cleared", flag_inherited_from: null, released: [], unflagged: [], reopened: [] };
  const withKey = (subject_flag: "direct" | "inherited" | null) =>
    proposal({ subject_flag, subject_flag_reason: subject_flag === "direct" ? "r" : null });
  const withoutKey = proposal();
  const prenodeEntry = proposal({
    subject_kind: "prenode",
    subject: "draft:HUSK",
    subject_label_snapshot: "draft:HUSK",
    subject_flag: null,
    subject_flag_reason: null,
  });

  const cases: Array<[string, NodeEditProposal | undefined, Node, ProposalClearing | undefined, LandedFlag | null]> = [
    // The card showed a flag of the node's own.
    ["direct, flagged", withKey("direct"), flagged, undefined, "still"],
    ["direct, unflagged", withKey("direct"), unflagged, undefined, null],
    ["direct, no node answered", withKey("direct"), undefined, undefined, null],
    ["direct, cleared", withKey("direct"), flagged, done, done],
    ["direct, no node answered, cleared", withKey("direct"), undefined, done, done],
    // An inherited flag: the accept makes the node a tip of its own.
    ["inherited, flagged", withKey("inherited"), flagged, undefined, "still"],
    ["inherited, unflagged", withKey("inherited"), unflagged, undefined, null],
    // The card showed no flag.
    ["null, flagged", withKey(null), flagged, undefined, "now"],
    ["null, unflagged", withKey(null), unflagged, undefined, null],
    // A prenode carries no flag, whatever its row holds.
    ["prenode entry, flagged", prenodeEntry, flagged, undefined, null],
    ["prenode answer, flagged", withKey(null), { status: "prenode", flagged: true }, undefined, null],
    // An older engine's entry, served without the key.
    ["no key, flagged", withoutKey, flagged, undefined, null],
    ["no key, unflagged", withoutKey, unflagged, undefined, null],
    // A press whose entry the host no longer holds.
    ["not held, flagged", undefined, flagged, undefined, null],
    ["not held, cleared", undefined, flagged, done, done],
  ];
  for (const [name, entry, node, clearing, expected] of cases) {
    it(name, () => {
      assert.deepEqual(landedFlag(entry, node, clearing), expected);
    });
  }
});

describe("a press with two cards on the page", () => {
  it("disables the pressed card's buttons alone", () => {
    const { doc } = mountCards([
      proposalCard(proposal({ subject_flag: "direct", subject_flag_reason: "r", subject_flag_token: "painted" })),
      proposalCard(proposal({ id: 8, subject_flag: "direct", subject_flag_reason: "r", subject_flag_token: "painted" })),
    ]);
    const disabled = (id: number) => buttons(doc, id).map(([, , , off]) => off);
    doc.querySelector<HTMLButtonElement>('[data-proposal="7"] [data-proposal-act="accept"]')!.click();
    assert.deepEqual(disabled(7), [true, true, true]);
    assert.deepEqual(disabled(8), [false, false, false]);
  });
});
