import { strict as assert } from "node:assert";
import { describe, it } from "node:test";

import { referenceCamera } from "../webview/graph/adapter";

describe("prose reference camera", () => {
  const bounds = { x0: 720, y0: 100, x1: 820, y1: 160 };
  const viewport = { width: 1000, height: 600, occludedRight: 380 };

  it("leaves the camera alone when the target is already visible beside the drawer", () => {
    assert.equal(referenceCamera(bounds, { pan: { x: -150, y: 0 }, zoom: 0.8 }, viewport), null);
  });

  it("pans a target hidden by the drawer at the current zoom", () => {
    const result = referenceCamera(bounds, { pan: { x: 0, y: 0 }, zoom: 0.8 }, viewport)!;
    assert.equal(result.zoom, 0.8);
    assert.ok(bounds.x0 * result.zoom + result.pan.x >= 24);
    assert.ok(bounds.x1 * result.zoom + result.pan.x <= 596);
  });

  it("zooms out only enough to fit a wide Stage header in the readable canvas", () => {
    const stage = { x0: 0, y0: 0, x1: 800, y1: 100 };
    const result = referenceCamera(stage, { pan: { x: 0, y: 0 }, zoom: 1 }, viewport)!;
    assert.ok(result.zoom < 1);
    assert.ok(stage.x0 * result.zoom + result.pan.x >= 24 - 1e-8);
    assert.ok(stage.x1 * result.zoom + result.pan.x <= 596 + 1e-8);
  });
});
