/** Shared project-guidance editor primitives.
 *
 * The standalone Project Guidance panel and the initialization wizard both edit
 * the same guidance entries — a title + content smart-field pair per entry, with
 * enable / reorder / delete. The field set and styling live here so the two
 * surfaces never drift; each panel keeps its own render glue and message wiring. */

/** Entry fields edited as smart-fields, by `fieldId` suffix `guidance:<id>:<field>`. */
export const GUIDANCE_FIELDS = ["title", "content"] as const;

/** Parse a guidance smart-field id `guidance:<id>:<field>`, or `null` when it is
 *  not a guidance flush. Split on ":" with the field last, so an entry id holding
 *  a ":" round-trips intact. */
export function parseGuidanceFieldId(fieldId: string): { entryId: string; field: string } | null {
  const parts = String(fieldId).split(":");
  if (parts[0] !== "guidance" || parts.length < 3) {
    return null;
  }
  const field = parts[parts.length - 1];
  const entryId = parts.slice(1, -1).join(":");
  if (!entryId || !(GUIDANCE_FIELDS as readonly string[]).includes(field)) {
    return null;
  }
  return { entryId, field };
}

/** The guidance-entry visual system, shared by the standalone panel and the wizard. */
export function guidanceEditorStyles(): string {
  return `
    .entry { border: 1px solid var(--vscode-panel-border); border-radius: 6px; padding: 8px 10px; margin: 8px 0; }
    .entry.lesson { border-color: var(--vscode-inputValidation-infoBorder, var(--vscode-charts-blue)); }
    .entry-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
    .entry-head .grow { flex: 1; }
    .lesson-banner { background: var(--vscode-textBlockQuote-background); border-left: 3px solid var(--vscode-charts-blue); padding: 4px 8px; margin-bottom: 6px; font-size: 12px; }
    .fld { margin: 6px 0; }
    .fld-label { font-size: 11px; color: var(--vscode-descriptionForeground); }
    .iconbtn { cursor: pointer; background: none; border: none; color: var(--vscode-descriptionForeground); opacity: 0.7; font-size: 12px; padding: 2px 6px; border-radius: 3px; }
    .iconbtn:hover { opacity: 1; color: var(--vscode-foreground); background: var(--vscode-toolbar-hoverBackground, rgba(127,127,127,0.15)); }`;
}
