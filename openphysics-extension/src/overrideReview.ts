/**
 * The curation gate's escape hatch, at the point of refusal.
 *
 * `POST /node` can refuse a write and name `override_review` in the refusal
 * text — the gate telling the human that they may overrule it on their own
 * judgement, with the override recorded against the node. This module is the
 * host-side half of that: it recognizes such a refusal and supplies the copy
 * for the confirmation that has to precede the retry. Kept vscode-free so the
 * recognition rule is tested directly.
 *
 * The retry is always a *deliberate* second write. Nothing here re-sends
 * anything on its own.
 */

/** The hint is emitted for the human caller only, and names the key exactly. */
const NAMES_OVERRIDE = /override_review/;

/** The daemon's own refusal for an endpoint that does not declare the key. A
 *  retry against that answer would only be refused again in the same words, so
 *  it is a refusal to report, not an override to offer. */
const UNKNOWN_KEY = /unknown key/i;

function errorText(error: unknown): string {
  if (error === undefined || error === null) return "";
  if (typeof error === "string") return error;
  const parts: string[] = [];
  if (error instanceof Error) parts.push(error.message);
  const detail = (error as { detail?: unknown }).detail;
  if (typeof detail === "string") parts.push(detail);
  else if (detail !== undefined && detail !== null) {
    try {
      parts.push(JSON.stringify(detail));
    } catch {
      parts.push(String(detail));
    }
  }
  if (parts.length === 0) parts.push(String(error));
  return parts.join(" ");
}

/** Whether a refused node write is the curation gate offering its override. */
export function offersOverrideReview(error: unknown): boolean {
  const text = errorText(error);
  return NAMES_OVERRIDE.test(text) && !UNKNOWN_KEY.test(text);
}

/** The button that commits the override. */
export const OVERRIDE_REVIEW_ACTION = "Override and write";

/** The modal confirm prompt. The gate refused on a Critic's objection, so the
 *  prompt says whose judgement replaces it and that the substitution is kept. */
export function overrideReviewConfirmationMessage(subject: string): string {
  return (
    `Write "${subject}" over the review gate?\n\n` +
    `The gate refused this on the review record, and you are overruling it on ` +
    `your own judgement. The override is recorded against the node.`
  );
}

/** The payload key the retry adds; the rest of the write is re-sent verbatim. */
export function withOverrideReview(
  payload: Record<string, unknown>,
): Record<string, unknown> {
  return { ...payload, override_review: true };
}
