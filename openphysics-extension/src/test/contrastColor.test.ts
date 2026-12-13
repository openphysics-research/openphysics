import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import { blendColor } from "../webview/graph/contrastColor";

describe("contrast colour blending", () => {
  it("returns opaque normalized endpoints and clamps strength to their interval", () => {
    assert.equal(blendColor("#ABC", "#123456", 1), "#aabbcc");
    assert.equal(blendColor("#ABC", "#123456", 0), "#123456");
    assert.equal(blendColor("#ABC", "#123456", 2), "#aabbcc");
    assert.equal(blendColor("#ABC", "#123456", -1), "#123456");
    assert.equal(blendColor("#aabbccff", "#123456ff", 1), "#aabbcc");
  });

  it("reduces contrast toward the parent while retaining a visible floor", () => {
    assert.equal(blendColor("#fff", "#000", 0.65), "#a6a6a6");
    assert.equal(blendColor("#000", "#fff", 0.65), "#595959");
    assert.equal(blendColor("#F0F2F5", "#F6F7F9", 0.7), "#f2f4f6",
      "a quiet light Goal remains distinct from its canvas");
    assert.equal(blendColor("#1D2128", "#171B21", 0.7), "#1b1f26",
      "a quiet dark Goal remains distinct from its canvas");
  });

  it("multiplies source alpha by strength before rounding channels", () => {
    assert.equal(blendColor("rgba(200, 100, 20, 0.5)", "rgb(20, 40, 60)", 0.4), "#383434");
    assert.equal(blendColor("rgba(200, 100, 20, 0.5)", "rgb(20, 40, 60)", 1), "#6e4628");
    assert.equal(blendColor("rgba(1, 1, 1, 0.5)", "#000", 0.5), "#000000",
      "compositing does not round an intermediate colour");
    assert.equal(blendColor("#fff0", "#123456", 1), "#123456");
    assert.equal(blendColor("#ffffff00", "#123456", 1), "#123456");
  });

  it("accepts equivalent hex and numeric rgb/rgba syntax", () => {
    const expected = blendColor("#3366cc", "#fafafa", 0.65);
    for (const foreground of ["#36c", "#3366CC", "rgb(51, 102, 204)", "rgba(51, 102, 204, 1)",
      "rgb(51 102 204)", "rgba(51 102 204 / 1)", " RGB(51 102 204 / 1) "]) {
      assert.equal(blendColor(foreground, "#fafafa", 0.65), expected, foreground);
    }
    const translucent = blendColor("#3366cc88", "#fafafa", 0.65);
    for (const foreground of ["#36c8", "rgba(51, 102, 204, 0.5333333333333333)",
      "rgb(51 102 204 / 0.5333333333333333)"]) {
      assert.equal(blendColor(foreground, "#fafafa", 0.65), translucent, foreground);
    }
    assert.equal(blendColor("rgb(-1, 300, 25.5)", "#000", 1), "#00ff1a",
      "numeric channels clamp and round like CSS colour channels");
  });

  it("preserves unsupported overrides and inputs that cannot produce an opaque composite", () => {
    for (const foreground of ["var(--custom)", "rebeccapurple", "color(display-p3 1 0 0)", "#12345",
      "rgb(20%, 40%, 60%)", "rgb(1, 2)", "rgba(1, 2, 3, nope)", "rgb(1 2 3 / 1 / 1)",
      "rgb(1 2 / 3)", "rgb(1 2 3 1)"]) {
      assert.equal(blendColor(foreground, "#fff", 0.65), foreground);
    }
    assert.equal(blendColor("#123", "var(--parent)", 0.65), "#123");
    assert.equal(blendColor("#123", "#ffff", NaN), "#123");
    assert.equal(blendColor("#123", "#ffffff80", 0.65), "#123");
  });
});
