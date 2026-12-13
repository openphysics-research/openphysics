import type { SharingDiffEntry, SharingDiffResponse, SharingWorkspaceUnitResponse } from "./types";

export function diffEntryId(entry: SharingDiffEntry): string {
  if (entry.id !== undefined) return entry.id;
  const anchor = Object.fromEntries(Object.entries(entry.anchor ?? {}).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0));
  return JSON.stringify([anchor, entry.path]);
}

export type DiffKind = "changed" | "added" | "removed";
export const diffKinds: readonly DiffKind[] = ["changed", "added", "removed"];

export function diffEntries(diff: SharingDiffResponse) {
  return Object.values(diff.families).flatMap(family =>
    diffKinds.flatMap(kind => family[kind].map(entry => ({ entry, kind, id: diffEntryId(entry) })))
  );
}

/** Show a short reading from the side that holds the unit. Binary payloads
 * use the same size and object identity as their full inspection. */
export function diffExcerpt(unit: SharingWorkspaceUnitResponse, entry: SharingDiffEntry) {
  const record = unit.content as Record<string, unknown> | null;
  if (!record || typeof record !== "object") return;
  const keys = [...(entry.fields ?? []), "statement", "content", "description", "text", "label", "title"];
  let field: string | undefined;
  let text: string | undefined;
  if (unit.shape === "file") {
    if (record.encoding === "utf-8" && typeof record.data === "string") {
      text = record.data;
    } else {
      text = [record.size != null ? String(record.size) + " bytes" : "", record.object].filter(Boolean).join(" · ");
    }
  } else {
    field = keys.find(key => typeof record[key] === "string" && record[key] !== "");
    text = field ? String(record[field]) : JSON.stringify(record, null, 2);
  }
  if (!text) return;
  const payload = text.length > 800 ? text.slice(0, 800) + "…" : text;
  return {name: entry.name || entry.path || unit.id, field, payload};
}
