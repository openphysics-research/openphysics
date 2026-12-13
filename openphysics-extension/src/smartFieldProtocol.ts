/**
 * Smart-field host <-> webview protocol.
 *
 * Pure and vscode-free, so it is unit-testable on its own; the webview-facing
 * string builders and KaTeX wiring live in `panels/smartField.ts` (which the
 * test build excludes alongside the rest of `panels/`).
 *
 * A consuming panel's `handleMessage` uses `isSmartFieldSaveRequest` to route an
 * autosave flush to a backend write, `revisionsConflict` to make the
 * optimistic-concurrency decision, and the reply builders to answer the webview
 * (`smartFieldSaved` on success, `smartFieldConflict` when the server moved under
 * the edit, `smartFieldExternal` to push an out-of-band SSE update down).
 */

export const SMARTFIELD_MESSAGE = {
  /** webview -> host: an autosave flush wants to persist `value` against `baseRevision`. */
  save: "smartfield:save",
  /** host -> webview: the write landed; adopt `revision` as the new base. */
  saved: "smartfield:saved",
  /** host -> webview: the server moved under the edit; offer reload/diff/overwrite. */
  conflict: "smartfield:conflict",
  /** host -> webview: an out-of-band (SSE) update; adopt if clean, nudge if dirty. */
  external: "smartfield:external",
  /** host -> webview: the write failed; un-stick the field and surface the error. */
  error: "smartfield:error",
} as const;

/**
 * Opaque optimistic-concurrency token. The host decides what it means — a
 * per-channel SSE revision counter today, an entity etag once the backend
 * exposes one — and the component only round-trips it. `null` opts a field out
 * of the conflict check (e.g. a setting where a concurrent agent write is not a
 * real hazard).
 */
export type SmartFieldRevision = number | string | null;

export interface SmartFieldSaveRequest {
  type: typeof SMARTFIELD_MESSAGE.save;
  fieldId: string;
  value: string;
  baseRevision: SmartFieldRevision;
}

/** A `{ type, payload }` pair a panel forwards through `this.post(type, payload)`. */
export interface SmartFieldReply {
  type: string;
  payload: Record<string, unknown>;
}

export function isSmartFieldSaveRequest(message: unknown): message is SmartFieldSaveRequest {
  if (!message || typeof message !== "object") {
    return false;
  }
  const candidate = message as Record<string, unknown>;
  return (
    candidate.type === SMARTFIELD_MESSAGE.save &&
    typeof candidate.fieldId === "string" &&
    typeof candidate.value === "string"
  );
}

/**
 * The optimistic-concurrency comparison. A conflict exists only when both
 * revisions are known and differ; a `null`/`undefined` on either side means
 * "no check" (the field opted out, or the server revision is unknown), so the
 * write proceeds.
 */
export function revisionsConflict(base: SmartFieldRevision, current: SmartFieldRevision): boolean {
  if (base == null || current == null) {
    return false;
  }
  return base !== current;
}

export function smartFieldSaved(fieldId: string, revision: SmartFieldRevision): SmartFieldReply {
  return { type: SMARTFIELD_MESSAGE.saved, payload: { fieldId, revision } };
}

export function smartFieldConflict(
  fieldId: string,
  serverValue: string,
  serverRevision: SmartFieldRevision
): SmartFieldReply {
  return {
    type: SMARTFIELD_MESSAGE.conflict,
    payload: { fieldId, serverValue, serverRevision },
  };
}

export function smartFieldExternal(
  fieldId: string,
  value: string,
  revision: SmartFieldRevision
): SmartFieldReply {
  return { type: SMARTFIELD_MESSAGE.external, payload: { fieldId, value, revision } };
}

export function smartFieldError(fieldId: string, message: string): SmartFieldReply {
  return { type: SMARTFIELD_MESSAGE.error, payload: { fieldId, message } };
}
