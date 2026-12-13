import * as vscode from "vscode";
import { BackendClient, BackendHttpError } from "../backendClient";
import { humanizeLabel } from "../labels";
import {
  OVERRIDE_REVIEW_ACTION,
  offersOverrideReview,
  overrideReviewConfirmationMessage,
  withOverrideReview,
} from "../overrideReview";
import type { NodeDetailResponse } from "../types";
import {
  revisionsConflict,
  smartFieldConflict,
  smartFieldSaved,
} from "./smartField";
import type { SmartFieldReply, SmartFieldRevision } from "./smartField";

export type NodeTextField = "description" | "content" | "notes";

/** Resolved drafts may be bare records; stable nodes and open drafts use the
 * usual detail envelope. Both carry complete field text, never a preview. */
function nodeText(detail: NodeDetailResponse, field: NodeTextField): string {
  const value = (detail.node ?? detail)[field];
  return typeof value === "string" ? value : "";
}

/** Save one human-authored field through the daemon's existing write rules.
 * Text itself is the field's revision. Stable node writes can only preflight
 * it: POST /node has no atomic revision contract. Draft text has an atomic
 * expected-value check on its narrower amendment route. */
export async function saveHumanNodeText(
  client: BackendClient,
  fieldId: string,
  label: string,
  field: NodeTextField,
  value: string,
  baseRevision: SmartFieldRevision,
): Promise<SmartFieldReply> {
  if (label.startsWith("draft:")) {
    if (field === "notes") throw new Error("Drafts do not have editable private notes.");
    try {
      const result = await client.updateDraftText(label, {
        field,
        value,
        ...(typeof baseRevision === "string" ? { expected_value: baseRevision } : {}),
      });
      return smartFieldSaved(fieldId, result.value);
    } catch (error) {
      if (!(error instanceof BackendHttpError) || error.status !== 409) throw error;
      const current = nodeText(await client.node(label), field);
      return smartFieldConflict(fieldId, current, current);
    }
  }

  if (baseRevision != null) {
    const current = nodeText(await client.node(label), field);
    if (revisionsConflict(baseRevision, current)) {
      return smartFieldConflict(fieldId, current, current);
    }
  }

  const payload = { [field]: value };
  try {
    await client.updateNode(label, payload);
  } catch (error) {
    // The curation refusal itself offers this escape hatch. Retry exactly
    // once, and only after the human explicitly confirms the recorded override.
    if (!offersOverrideReview(error)) throw error;
    const choice = await vscode.window.showWarningMessage(
      overrideReviewConfirmationMessage(humanizeLabel(label)),
      { modal: true, detail: error instanceof Error ? error.message : String(error) },
      OVERRIDE_REVIEW_ACTION,
    );
    if (choice !== OVERRIDE_REVIEW_ACTION) throw error;
    await client.updateNode(label, withOverrideReview(payload));
  }
  return smartFieldSaved(fieldId, value);
}
