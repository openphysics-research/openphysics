import test from "node:test";
import assert from "node:assert/strict";
import {
  SMARTFIELD_MESSAGE,
  isSmartFieldSaveRequest,
  revisionsConflict,
  smartFieldSaved,
  smartFieldConflict,
  smartFieldExternal,
  smartFieldError,
} from "../smartFieldProtocol";

test("message names share the smartfield: namespace the client runtime keys on", () => {
  for (const name of Object.values(SMARTFIELD_MESSAGE)) {
    assert.ok(name.startsWith("smartfield:"), `${name} must be namespaced`);
  }
  assert.equal(SMARTFIELD_MESSAGE.save, "smartfield:save");
  assert.equal(SMARTFIELD_MESSAGE.saved, "smartfield:saved");
  assert.equal(SMARTFIELD_MESSAGE.conflict, "smartfield:conflict");
  assert.equal(SMARTFIELD_MESSAGE.external, "smartfield:external");
});

test("isSmartFieldSaveRequest accepts a well-formed flush", () => {
  assert.equal(
    isSmartFieldSaveRequest({
      type: "smartfield:save",
      fieldId: "workflow.max_rounds",
      value: "3",
      baseRevision: 7,
    }),
    true
  );
  // baseRevision may be any opaque token, including null (opted-out field)
  assert.equal(
    isSmartFieldSaveRequest({ type: "smartfield:save", fieldId: "x", value: "", baseRevision: null }),
    true
  );
});

test("isSmartFieldSaveRequest rejects the wrong shape", () => {
  assert.equal(isSmartFieldSaveRequest(undefined), false);
  assert.equal(isSmartFieldSaveRequest(null), false);
  assert.equal(isSmartFieldSaveRequest("smartfield:save"), false);
  assert.equal(isSmartFieldSaveRequest({ type: "smartfield:saved", fieldId: "x", value: "" }), false);
  assert.equal(isSmartFieldSaveRequest({ type: "smartfield:save", fieldId: 1, value: "" }), false);
  assert.equal(isSmartFieldSaveRequest({ type: "smartfield:save", fieldId: "x" }), false);
});

test("revisionsConflict flags a divergence only when both revisions are known", () => {
  assert.equal(revisionsConflict(7, 7), false);
  assert.equal(revisionsConflict(7, 8), true);
  assert.equal(revisionsConflict("etag-a", "etag-a"), false);
  assert.equal(revisionsConflict("etag-a", "etag-b"), true);
  // a null on either side means "no check" (opted-out field, or unknown server rev)
  assert.equal(revisionsConflict(null, 8), false);
  assert.equal(revisionsConflict(7, null), false);
  assert.equal(revisionsConflict(null, null), false);
});

test("reply builders carry the field id and payload the runtime expects", () => {
  assert.deepEqual(smartFieldSaved("workflow.max_rounds", 8), {
    type: "smartfield:saved",
    payload: { fieldId: "workflow.max_rounds", revision: 8 },
  });
  assert.deepEqual(smartFieldConflict("conventions", "theirs", 9), {
    type: "smartfield:conflict",
    payload: { fieldId: "conventions", serverValue: "theirs", serverRevision: 9 },
  });
  assert.deepEqual(smartFieldExternal("research_question", "new value", 10), {
    type: "smartfield:external",
    payload: { fieldId: "research_question", value: "new value", revision: 10 },
  });
  assert.deepEqual(smartFieldError("conventions", "Not Found"), {
    type: "smartfield:error",
    payload: { fieldId: "conventions", message: "Not Found" },
  });
});
