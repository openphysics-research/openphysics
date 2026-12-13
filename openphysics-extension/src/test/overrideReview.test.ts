// Importing the vscode double first installs the `require("vscode")` hook
// before nodeInspectorPanel (which imports vscode) loads below.
import { recorded, resetVscodeMock, responses, vscodeMock } from "./vscodeMock";
import { NodeInspectorPanel } from "../panels/nodeInspectorPanel";

import { strict as assert } from "node:assert";
import { describe, it, test } from "node:test";
import type * as vscode from "vscode";
import { BackendHttpError } from "../backendClient";
import { SMARTFIELD_MESSAGE } from "../smartFieldProtocol";
import {
  OVERRIDE_REVIEW_ACTION,
  offersOverrideReview,
  overrideReviewConfirmationMessage,
  withOverrideReview,
} from "../overrideReview";

/** The daemon's own curation refusal, verbatim from the gate's hint text. */
const GATE_REFUSAL =
  "Prenode draft:UNAPPROVED is not Critic-APPROVED, so it cannot be curated into a " +
  "graph node. It needs a closed-round verdict clearing WARNING from a Critic in the " +
  "target's current revision. Pass override_review=true to promote it anyway on your " +
  "own judgement; the override is recorded against the node.";

const UNKNOWN_KEY_REFUSAL =
  "Unknown key(s) for this endpoint: override_review. Accepted: assumptions, content, " +
  "dependencies, description, draft_handle, label, notes, paper_references, status, tags, " +
  "variables_introduced, variables_used.";

describe("recognizing the curation gate's offer", () => {
  it("recognizes the gate's own refusal", () => {
    assert.equal(offersOverrideReview(new BackendHttpError(400, GATE_REFUSAL, GATE_REFUSAL)), true);
  });

  it("reads the key out of a structured detail too", () => {
    const error = new BackendHttpError(400, { message: GATE_REFUSAL }, "OpenPhysics engine returned HTTP 400");
    assert.equal(offersOverrideReview(error), true);
  });

  it("ignores an ordinary refusal that never names the key", () => {
    assert.equal(
      offersOverrideReview(new BackendHttpError(400, "Node LOCKED_RESULT is locked.", "Node LOCKED_RESULT is locked.")),
      false,
    );
  });

  it("ignores a transport failure", () => {
    assert.equal(offersOverrideReview(new Error("fetch failed")), false);
    assert.equal(offersOverrideReview(undefined), false);
    assert.equal(offersOverrideReview(null), false);
  });

  it("does not offer an override the endpoint has just said it does not accept", () => {
    const error = new BackendHttpError(400, UNKNOWN_KEY_REFUSAL, UNKNOWN_KEY_REFUSAL);
    assert.equal(
      offersOverrideReview(error),
      false,
      "retrying that answer would only be refused again in the same words",
    );
  });

  it("adds the key without disturbing the rest of the write", () => {
    const payload = { content: "the statement" };
    assert.deepEqual(withOverrideReview(payload), {
      content: "the statement",
      override_review: true,
    });
    assert.deepEqual(payload, { content: "the statement" }, "the original is left alone");
  });

  it("names the subject and what the override costs", () => {
    const prompt = overrideReviewConfirmationMessage("Horizon area");
    assert.match(prompt, /"Horizon area"/);
    assert.match(prompt, /recorded against the node/);
  });
});

// ---- the control, at the refusal point --------------------------------------

interface Write {
  label: string;
  payload: Record<string, unknown>;
}

/** A node inspector over a client whose first `POST /node` refuses. */
async function openInspector(refusal: unknown, laterRefusals: unknown[] = []) {
  resetVscodeMock();
  const writes: Write[] = [];
  const failures = [refusal, ...laterRefusals];
  const lines: string[] = [];
  const client = {
    node: async () => ({ node: { label: "HORIZON_AREA", content: "old" } }),
    blame: async () => undefined,
    nodeContext: async () => undefined,
    settings: async () => ({ workflow: {} }),
    listProposals: async () => [],
    updateNode: async (label: string, payload: Record<string, unknown>) => {
      writes.push({ label, payload });
      const failure = failures.shift();
      if (failure) throw failure;
      return {};
    },
  };
  const panel = new NodeInspectorPanel(
    { extensionUri: vscodeMock.Uri.file("/tmp") } as unknown as vscode.ExtensionContext,
    async () => client as never,
    () => undefined,
    () => undefined,
    (line) => lines.push(line),
  );
  await panel.open("HORIZON_AREA");
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  return { panel, writes, lines };
}

function saveContent(): Promise<void> {
  return recorded.webviewPanels.at(-1)!.__receive({
    type: SMARTFIELD_MESSAGE.save,
    fieldId: "node:HORIZON_AREA:content",
    value: "the corrected statement",
    baseRevision: null,
  });
}

function postsOfType(type: string): Array<Record<string, unknown>> {
  return recorded.posted.filter(
    (m): m is Record<string, unknown> => (m as { type?: string })?.type === type,
  );
}

const gateError = (): BackendHttpError => new BackendHttpError(400, GATE_REFUSAL, GATE_REFUSAL);

test("an ordinary refusal offers nothing and reaches the field unchanged", async () => {
  const denied = new BackendHttpError(400, "Node HORIZON_AREA is locked.", "Node HORIZON_AREA is locked.");
  const { writes } = await openInspector(denied);
  await saveContent();

  assert.equal(recorded.showWarningMessage.length, 0, "no override is offered");
  assert.equal(writes.length, 1, "and nothing is re-sent");
  assert.match(String(postsOfType(SMARTFIELD_MESSAGE.error).at(-1)!.message), /is locked/);
});

test("a refusal naming override_review offers the confirm before anything is re-sent", async () => {
  const { writes } = await openInspector(gateError());
  // An empty response queue resolves to undefined — the user dismissed the modal.
  await saveContent();

  assert.equal(recorded.showWarningMessage.length, 1, "the control appears at the refusal");
  const [prompt, options, action] = recorded.showWarningMessage[0];
  assert.match(String(prompt), /over the review gate/);
  assert.equal((options as { modal?: boolean }).modal, true);
  assert.equal(action, OVERRIDE_REVIEW_ACTION);
  assert.equal(writes.length, 1, "a dismissed confirm never re-sends the write");
  assert.match(String(postsOfType(SMARTFIELD_MESSAGE.error).at(-1)!.message), /override_review/);
});

test("confirming re-sends the same write with override_review:true", async () => {
  const { writes } = await openInspector(gateError());
  responses.showWarningMessage.push(OVERRIDE_REVIEW_ACTION);
  await saveContent();

  assert.deepEqual(writes, [
    { label: "HORIZON_AREA", payload: { content: "the corrected statement" } },
    {
      label: "HORIZON_AREA",
      payload: { content: "the corrected statement", override_review: true },
    },
  ]);
  assert.equal(postsOfType(SMARTFIELD_MESSAGE.error).length, 0, "the field un-sticks on success");
  assert.equal(postsOfType(SMARTFIELD_MESSAGE.saved).length, 1);
});

test("a refused override lands at the field rather than looping", async () => {
  const second = new BackendHttpError(400, UNKNOWN_KEY_REFUSAL, UNKNOWN_KEY_REFUSAL);
  const { writes } = await openInspector(gateError(), [second]);
  responses.showWarningMessage.push(OVERRIDE_REVIEW_ACTION);
  await saveContent();

  assert.equal(writes.length, 2, "one retry, not a loop");
  assert.equal(recorded.showWarningMessage.length, 1, "and the control is not offered again");
  assert.match(String(postsOfType(SMARTFIELD_MESSAGE.error).at(-1)!.message), /Unknown key/);
});
