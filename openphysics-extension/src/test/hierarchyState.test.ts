import { strict as assert } from "node:assert";
import { describe, it } from "node:test";

import type { HierarchyFoldStateV2 } from "../webview/graph/hierarchyTypes";
import {
  HIERARCHY_STATE_MAX_ITEMS,
  HierarchyStateValidationError,
  hierarchyFoldStateIdentity,
  normalizeHierarchyFoldState,
  serializeHierarchyFoldState,
  tryNormalizeHierarchyFoldState,
} from "../webview/graph/hierarchyState";

function rawState(): HierarchyFoldStateV2 {
  return {
    version: 2,
    policy: {
      version: 1,
      stageShape: "boxy",
      stageCollision: "clean",
      stageMembers: "cards",
      routingSpacing: 18,
    },
    sourceHierarchyIdentity: "hierarchy-source-17",
    revision: 41,
    nextColumnId: 3,
    processedBatchKeys: ["stage:z", "stage:a", "loose:1"],
    // Column order is a west-to-east semantic address and is intentionally
    // not sorted by id.  Tenants, by contrast, are canonicalized by goal.
    columns: [
      {
        id: 2,
        width: 220,
        tenants: [
          { goalId: "goal:b", horizontalOffset: 14, layer0: 0, layer1: 2, foundedAtMs: 200, lastActiveAtMs: 500 },
          { goalId: "goal:a", horizontalOffset: 0, layer0: 3, layer1: 4, foundedAtMs: 100, lastActiveAtMs: 150 },
        ],
      },
      {
        id: 0,
        width: 180,
        tenants: [{ goalId: "goal:c", horizontalOffset: -8, layer0: -1, layer1: 1, foundedAtMs: 50, lastActiveAtMs: 60 }],
      },
    ],
    westColumnIds: [2, 0],
    anchorColumnById: { "2": 0 },
    frames: [
      {
        key: "stage:b",
        goalId: "goal:b",
        relativeX: 30,
        width: 90,
        layer0: 0,
        layer1: 2,
        foundedAtMs: 300,
        memberLabels: ["b-node"],
      },
      {
        key: "stage:a",
        goalId: "goal:a",
        relativeX: 10,
        width: 80,
        layer0: 3,
        layer1: 4,
        foundedAtMs: 120,
        memberLabels: ["z-node", "a-node"],
      },
      {
        key: "stage:c",
        goalId: "goal:c",
        relativeX: 20,
        width: 70,
        layer0: -1,
        layer1: 1,
        foundedAtMs: 55,
        memberLabels: ["c-node"],
      },
    ],
    nodeOffsets: { "z-node": 42.5, "a-node": 11, "b-node": 5, "c-node": 0 },
    verticalOrigin: 720,
    horizontalOrigin: 112,
    edgeTensions: { "b-node→a-node": [0.42, 0.6] },
  };
}

function jsonClone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function assertRejectsState(mutator: (value: any) => void, expectedPath?: string): void {
  const candidate = jsonClone(rawState()) as any;
  mutator(candidate);
  assert.throws(
    () => normalizeHierarchyFoldState(candidate),
    (error: unknown) => {
      assert.ok(error instanceof HierarchyStateValidationError);
      if (expectedPath) assert.equal(error.path, expectedPath);
      return true;
    },
  );
}

describe("hierarchy fold state V2", () => {
  it("round-trips as a canonical semantic state and preserves source identity/revision", () => {
    const normalized = normalizeHierarchyFoldState(rawState());
    const roundTrip = normalizeHierarchyFoldState(JSON.parse(serializeHierarchyFoldState(normalized)));
    assert.deepEqual(roundTrip, normalized);
    assert.equal(roundTrip.sourceHierarchyIdentity, "hierarchy-source-17");
    assert.equal(roundTrip.revision, 41);
    assert.deepEqual(roundTrip.columns.map((column) => column.id), [2, 0]);
    assert.deepEqual(roundTrip.columns[0].tenants.map((tenant) => tenant.goalId), ["goal:a", "goal:b"]);
    assert.deepEqual(roundTrip.frames.map((frame) => frame.key), ["stage:a", "stage:b", "stage:c"]);
    assert.deepEqual(roundTrip.frames[0].memberLabels, ["a-node", "z-node"]);
    assert.equal(Object.prototype.hasOwnProperty.call(roundTrip, "x"), false);
  });

  it("canonicalizes reorderable collections and record keys without changing ordered columns", () => {
    const candidate = jsonClone(rawState()) as any;
    candidate.processedBatchKeys.reverse();
    candidate.westColumnIds.reverse();
    candidate.frames.reverse();
    candidate.frames[0].memberLabels.reverse();
    candidate.columns[0].tenants.reverse();
    candidate.nodeOffsets = { "c-node": 0, "a-node": 11, "b-node": 5, "z-node": 42.5 };
    candidate.edgeTensions = { "b-node→a-node": [0.42, 0.6] };
    const original = normalizeHierarchyFoldState(rawState());
    const reordered = normalizeHierarchyFoldState(candidate);
    assert.deepEqual(reordered, original);
    assert.equal(hierarchyFoldStateIdentity(candidate), hierarchyFoldStateIdentity(rawState()));
    assert.equal(serializeHierarchyFoldState(candidate), serializeHierarchyFoldState(rawState()));
  });

  it("rejects exact-version and policy drift", () => {
    assertRejectsState((state) => { state.version = 1; }, "$.version");
    assertRejectsState((state) => { state.policy.stageCollision = "pack"; }, "$.policy.stageCollision");
    assertRejectsState((state) => { state.policy.extra = true; }, "$.policy");
    assertRejectsState((state) => { state.extra = true; }, "$");
  });

  it("rejects non-finite, out-of-domain, and incoherent numeric values", () => {
    assertRejectsState((state) => { state.policy.routingSpacing = Number.NaN; }, "$.policy.routingSpacing");
    assertRejectsState((state) => { state.columns[0].width = Number.POSITIVE_INFINITY; }, "$.columns[0].width");
    assertRejectsState((state) => { state.nextColumnId = 2; }, "$.nextColumnId");
    assertRejectsState((state) => { state.columns[0].id = -1; }, "$.columns[0].id");
    assertRejectsState((state) => { state.columns[0].tenants[0].layer1 = -2; }, "$.columns[0].tenants[0]");
    assertRejectsState((state) => { state.columns[0].tenants[0].lastActiveAtMs = 99; }, "$.columns[0].tenants[0]");
    assertRejectsState((state) => { state.frames[0].relativeX = 200; }, "$.frames[0]");
    assertRejectsState((state) => { state.nodeOffsets["b-node"] = Number.NEGATIVE_INFINITY; }, "$.nodeOffsets.b-node");
    assertRejectsState((state) => { state.edgeTensions["b-node→a-node"] = [1.1, 0.4]; }, "$.edgeTensions.b-node→a-node");
  });

  it("rejects duplicate ownership, duplicate collections, bad anchors, and bad references", () => {
    assertRejectsState((state) => { state.processedBatchKeys.push("stage:a"); }, "$.processedBatchKeys");
    assertRejectsState((state) => { state.westColumnIds.push(2); }, "$.westColumnIds");
    assertRejectsState((state) => { state.columns[1].tenants[0].goalId = "goal:b"; }, "$.columns[1].tenants[0].goalId");
    assertRejectsState((state) => { state.anchorColumnById["9"] = 0; }, "$.anchorColumnById.9");
    assertRejectsState((state) => { state.anchorColumnById["2"] = 2; }, "$.anchorColumnById.2");
    assertRejectsState((state) => { state.frames[1].key = "stage:b"; }, "$.frames[1].key");
    assertRejectsState((state) => { state.frames[1].goalId = "missing"; }, "$.frames[1].goalId");
    assertRejectsState((state) => { state.frames[1].memberLabels.push("b-node"); }, "$.frames[1].memberLabels");
    assertRejectsState((state) => { delete state.nodeOffsets["a-node"]; }, "$.nodeOffsets");
    assertRejectsState((state) => { state.nodeOffsets.orphan = 1; }, "$.nodeOffsets.orphan");
  });

  it("bounds record-valued collections before canonical sorting", () => {
    assertRejectsState((state) => {
      state.edgeTensions = Object.fromEntries(
        Array.from({ length: HIERARCHY_STATE_MAX_ITEMS + 1 }, (_, index) => [`e${index}`, [0.4, 0.4]]),
      );
    }, "$.edgeTensions");
  });

  it("offers a non-throwing probe for persistence adapters", () => {
    const good = tryNormalizeHierarchyFoldState(rawState());
    assert.equal(good.ok, true);
    if (good.ok) assert.equal(good.state.version, 2);
    const bad = tryNormalizeHierarchyFoldState({ version: 99 });
    assert.equal(bad.ok, false);
    if (!bad.ok) assert.equal(bad.error.path, "$");
  });
});
