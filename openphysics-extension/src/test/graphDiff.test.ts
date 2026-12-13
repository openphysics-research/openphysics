import { strict as assert } from "node:assert";
import { describe, it } from "node:test";

import { diffGraph } from "../graphDiff";
import { GraphNode } from "../types";

const node = (label: string, extra: Partial<GraphNode> = {}): GraphNode => ({
  label,
  status: "provisional",
  dependencies: [],
  ...extra,
});

describe("diffGraph", () => {
  it("treats the first snapshot as all-added", () => {
    const delta = diffGraph(undefined, [node("A"), node("B")]);
    assert.equal(delta!.added.length, 2);
    assert.equal(delta!.changed.length, 0);
    assert.equal(delta!.removed.length, 0);
  });

  it("returns null when nothing changed", () => {
    const snapshot = [node("A"), node("B", { dependencies: ["A"] })];
    assert.equal(diffGraph(snapshot, snapshot.map((n) => ({ ...n }))), null);
  });

  it("detects additions, field changes, and removals in one pass", () => {
    const prev = [node("A"), node("B", { status: "provisional" }), node("GONE")];
    const next = [
      node("A"),
      node("B", { status: "verified", review_state: "local_verified" }),
      node("NEW", { dependencies: ["B"] }),
    ];
    const delta = diffGraph(prev, next)!;
    assert.deepEqual(delta.added.map((n) => n.label), ["NEW"]);
    assert.deepEqual(delta.changed.map((n) => n.label), ["B"]);
    assert.equal(delta.changed[0].status, "verified");
    assert.deepEqual(delta.removed, ["GONE"]);
  });

  it("a draft resolving into a stable node is a change, not a churn", () => {
    const prev = [node("draft:X", { status: "prenode", draft_handle: "draft:X" })];
    const next = [node("draft:X", { status: "provisional", draft_handle: "draft:X" })];
    const delta = diffGraph(prev, next)!;
    assert.equal(delta.changed.length, 1);
    assert.equal(delta.added.length, 0);
    assert.equal(delta.removed.length, 0);
  });

  it("flag overlay changes surface as changed records", () => {
    const prev = [node("A"), node("B", { flagged: false })];
    const next = [node("A"), node("B", { flagged: true, flag_source: "inherited", flag_source_label: "T" })];
    const delta = diffGraph(prev, next)!;
    assert.deepEqual(delta.changed.map((n) => n.label), ["B"]);
  });
});
