import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import {
  layoutNodeLabel,
  NODE_LABEL_FADE_ROOM_PX,
  NODE_LABEL_LINE_HEIGHT,
  NODE_LABEL_MAX_FONT_PX,
  NODE_LABEL_MIN_FONT_PX,
  NODE_LABEL_PADDING_PX,
  NODE_LABEL_REFERENCE_FONT_PX,
  prepareNodeLabel,
} from "../webview/graph/nodeLabels";

const measure = (text: string): number => Array.from(text).length * 5;
const padding = NODE_LABEL_PADDING_PX * 2;
const lineHeight = NODE_LABEL_REFERENCE_FONT_PX * NODE_LABEL_LINE_HEIGHT;

describe("adaptive node label fitting", () => {
  it("normalizes whitespace and handles empty or invalid geometry safely", () => {
    let calls = 0;
    const empty = prepareNodeLabel(" \n\t ", () => { calls++; return 0; });
    assert.equal(calls, 0);
    assert.equal(layoutNodeLabel(empty, 100, 40, 1, false), null);
    const prepared = prepareNodeLabel("  Field\n  equations\t [!]  ", measure);
    assert.equal(prepared.text, "Field equations [!]");
    for (const [width, height, zoom] of [[0, 40, 1], [100, 0, 1], [100, 40, 0],
      [NaN, 40, 1], [100, Infinity, 1], [100, 40, NaN]]) {
      assert.equal(layoutNodeLabel(prepared, width, height, zoom, true), null);
    }
    assert.equal(layoutNodeLabel(prepareNodeLabel("Invalid", () => NaN), 100, 40, 1, true), null);
  });

  it("uses readable screen fonts that grow naturally and stop at the cap", () => {
    const prepared = prepareNodeLabel("Field equations", measure);
    for (const [zoom, expected] of [[0.1, NODE_LABEL_MIN_FONT_PX],
      [1, NODE_LABEL_REFERENCE_FONT_PX], [4, NODE_LABEL_MAX_FONT_PX]]) {
      const layout = layoutNodeLabel(prepared, 200, 100, zoom, false);
      assert.ok(layout);
      assert.equal(layout.fontPx, expected);
      assert.deepEqual(layout.lines, ["Field equations"]);
      assert.equal(layout.truncated, false);
    }
  });

  it("wraps words into two lines and fits only one line on a short card", () => {
    const prepared = prepareNodeLabel("Newton field equations", measure);
    const wrapped = layoutNodeLabel(prepared, 60 + padding, lineHeight * 2 + padding, 1, true);
    assert.ok(wrapped);
    assert.deepEqual(wrapped.lines, ["Newton field", "equations"]);
    assert.equal(wrapped.truncated, false);
    const short = layoutNodeLabel(prepared, 60 + padding, lineHeight + padding, 1, true);
    assert.ok(short);
    assert.equal(short.lines.length, 1);
    assert.ok(short.lines[0].endsWith("…"));
    assert.equal(short.truncated, true);
  });

  it("prefers complete words over a longer prefix obtained by breaking words", () => {
    const text = "Hadamard hard charge no insertion corner terms";
    const prepared = prepareNodeLabel(text, measure);
    for (const width of [45, 55, 65, 75, 85]) {
      const layout = layoutNodeLabel(prepared, width + padding, lineHeight * 2 + padding, 1, true);
      assert.ok(layout);
      const visible = layout.lines.map((line) => line.replace(/…$/u, ""));
      for (const line of visible) {
        assert.ok(line.split(" ").every((word) => text.split(" ").includes(word)),
          `${JSON.stringify(layout.lines)} breaks a word`);
      }
      assert.ok(text.startsWith(visible.join(" ")));
    }
  });

  it("starts ordinary labels fading in on a 144 by 48 card around zoom .35", () => {
    const prepared = prepareNodeLabel("Hadamard hard charge", measure);
    const emerging = layoutNodeLabel(prepared, 144 * 0.35, 48 * 0.35, 0.35, false);
    const readable = layoutNodeLabel(prepared, 144 * 0.4, 48 * 0.4, 0.4, false);
    assert.ok(emerging && readable);
    assert.ok(emerging.opacity > 0 && emerging.opacity < 1);
    assert.equal(readable.opacity, 1);
  });

  it("allows complete short names but suppresses fragments of a longer title", () => {
    const minimumLineHeight = NODE_LABEL_MIN_FONT_PX * NODE_LABEL_LINE_HEIGHT;
    const shortWidth = measure("QED") * NODE_LABEL_MIN_FONT_PX / NODE_LABEL_REFERENCE_FONT_PX;
    const short = layoutNodeLabel(prepareNodeLabel("QED", measure), shortWidth + padding,
      minimumLineHeight + padding, 0.2, true);
    assert.ok(short);
    assert.deepEqual(short.lines, ["QED"]);
    const long = prepareNodeLabel("Quantum electrodynamics", measure);
    const minimumPrefixWidth = measure("Quantu…") * NODE_LABEL_MIN_FONT_PX / NODE_LABEL_REFERENCE_FONT_PX;
    assert.equal(layoutNodeLabel(long, minimumPrefixWidth + padding - 0.01,
      minimumLineHeight + padding, 1, true), null);
    const readable = layoutNodeLabel(long, minimumPrefixWidth + padding,
      minimumLineHeight + padding, 1, true);
    assert.ok(readable);
    assert.deepEqual(readable.lines, ["Quantu…"]);
    assert.equal(readable.fontPx, NODE_LABEL_MIN_FONT_PX);
  });

  it("fades smoothly with room around the minimum fit and lets priority bypass only the fade", () => {
    const prepared = prepareNodeLabel("QED", measure);
    const width = measure("QED") * NODE_LABEL_MIN_FONT_PX / NODE_LABEL_REFERENCE_FONT_PX + padding;
    const height = NODE_LABEL_MIN_FONT_PX * NODE_LABEL_LINE_HEIGHT + padding;
    const opacities = [0, NODE_LABEL_FADE_ROOM_PX / 2, NODE_LABEL_FADE_ROOM_PX].map((room) => {
      const layout = layoutNodeLabel(prepared, width + room, height + room, 0.2, false);
      assert.ok(layout);
      return layout.opacity;
    });
    for (const [index, expected] of [0, 0.5, 1].entries()) {
      assert.ok(Math.abs(opacities[index] - expected) < 1e-12);
    }
    assert.equal(layoutNodeLabel(prepared, width, height, 0.2, true)?.opacity, 1);
    assert.equal(layoutNodeLabel(prepared, width - 0.01, height, 0.2, true), null);
  });

  it("breaks unbroken titles and truncates on Unicode codepoint boundaries", () => {
    const unbroken = layoutNodeLabel(prepareNodeLabel("abcdefghijklmnop", measure),
      40 + padding, lineHeight * 2 + padding, 1, true);
    assert.ok(unbroken);
    assert.deepEqual(unbroken.lines, ["abcdefgh", "ijklmnop"]);
    assert.equal(unbroken.truncated, false);
    const unicode = layoutNodeLabel(prepareNodeLabel("αβ😀🧪γδ😀🧪εζηθ", measure),
      35 + padding, lineHeight + padding, 1, true);
    assert.ok(unicode);
    assert.deepEqual(unicode.lines, ["αβ😀🧪γδ…"]);
    assert.equal(unicode.truncated, true);
  });

  it("keeps measured proportional text and line boxes inside both padded dimensions", () => {
    const text = "AVeryLongIdentifier followed by narrow iii and wide WWW [!]";
    const proportionalMeasure = (value: string): number => {
      const glyphWidths: Record<string, number> = { i: 2, W: 10, " ": 2.5, "…": 7 };
      return Array.from(value).reduce((sum, char) => sum + (glyphWidths[char] ?? 5.5), 0)
        + (value.match(/AV/g)?.length ?? 0) * 1.3;
    };
    const prepared = prepareNodeLabel(text, proportionalMeasure);
    for (let width = 8; width < 190; width += 7) {
      for (let height = 8; height < 60; height += 5) {
        for (const zoom of [0.1, 0.7, 1, 2]) {
          const layout = layoutNodeLabel(prepared, width, height, zoom, true);
          if (!layout) continue;
          assert.ok(layout.fontPx >= NODE_LABEL_MIN_FONT_PX);
          assert.ok(layout.fontPx <= NODE_LABEL_MAX_FONT_PX);
          assert.ok(layout.lines.length >= 1 && layout.lines.length <= 2);
          assert.ok(layout.lines.length * NODE_LABEL_LINE_HEIGHT * layout.fontPx <= height - padding + 1e-6);
          for (const line of layout.lines) {
            assert.equal(line, line.trim());
            assert.ok(proportionalMeasure(line) * layout.fontPx / NODE_LABEL_REFERENCE_FONT_PX <= width - padding + 1e-6,
              `${JSON.stringify(line)} overflows ${width}px at ${layout.fontPx}px`);
          }
          assert.ok(text.replace(/ /g, "").startsWith(layout.lines.join("").replace(/[ …]/g, "")));
          assert.equal(layout.lines.at(-1)!.endsWith("…"), layout.truncated);
        }
      }
    }
  });

  it("prepares a linear number of candidates and never measures during zoom", () => {
    const text = "Longword title ".repeat(30).trim();
    let calls = 0;
    const prepared = prepareNodeLabel(text, (value) => { calls++; return measure(value); });
    assert.ok(calls <= Array.from(text).length * 7);
    assert.ok(prepared.candidates.length <= Array.from(text).length * 3);
    const before = calls;
    const expected = layoutNodeLabel(prepared, 120, 40, 1, false);
    for (let index = 0; index < 200; index++) layoutNodeLabel(prepared, 120, 40, 0.1 + index / 100, false);
    assert.deepEqual(layoutNodeLabel(prepared, 120, 40, 1, false), expected);
    assert.equal(calls, before);
  });
});
