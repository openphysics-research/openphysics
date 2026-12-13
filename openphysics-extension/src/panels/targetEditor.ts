/** Shared target-editor primitives.
 *
 * The dashboard board and the initialization wizard both render the same target
 * card — six smart-fields, a type select, make-plan, lifecycle transitions. These
 * primitives (the field set, the card styling, and the smart-field save plumbing)
 * are the parts that would silently drift if each surface kept its own copy, so
 * they live here and both panels import them. The render glue stays per-panel: the
 * dashboard wraps the card in a reorderable, partitioned board; the wizard shows a
 * plain editor list. */

/** The target fields rendered as smart-fields, by `fieldId` suffix. */
export const TARGET_SMARTFIELDS = [
  "label",
  "deliverables",
  "suggested_stages",
  "suggested_nodes",
  "dependencies",
  "one_off_instructions",
] as const;

/** Fields whose smart-field text is newline-split back into a `string[]` on save. */
export const TARGET_LIST_FIELDS = new Set([
  "deliverables",
  "suggested_stages",
  "suggested_nodes",
  "dependencies",
  "one_off_instructions",
]);

export interface TargetFieldSpec {
  field: string;
  label: string;
  kind: "tex" | "plain";
  multiline: boolean;
  /** Primary fields sit in the open card; the rest live behind "More fields". */
  primary: boolean;
  /** Empty-state hint shown greyed when the smart-field is blank. */
  placeholder?: string;
  /** Point-of-use explanation shown by an adjacent circled information cue. */
  help?: string;
}

export const SUGGESTED_STAGES_HELP =
  'A Stage is a unit of work at a level of granularity between an entire target ' +
  'and an individual Step in a computation. ' +
  'For example, if the target is "Compute the 1-loop correction to the gluon propagator," ' +
  'a Stage might be "Write the correction in terms of a basis of integrals." Agents use ' +
  'Step for much more granular manipulations.\n\n' +
  'The suggested Stages in a target let you give agents hints about how to decompose the ' +
  'computation. Agents are not required to follow them, but they can provide a push in ' +
  'the right direction.';

/** The editor fields in display order. TeX render-on-blur for prose; plain for
 *  id lists. Embedded verbatim into each panel's webview as a JS literal. */
export const TARGET_FIELD_SPECS: TargetFieldSpec[] = [
  { field: "label", label: "Label", kind: "tex", multiline: false, primary: true, placeholder: "What this target achieves" },
  { field: "deliverables", label: "Deliverables (one per line)", kind: "tex", multiline: true, primary: true, placeholder: "e.g. the 1-loop self-energy integral, or the zeros of $J_1(x)$" },
  { field: "suggested_stages", label: "Suggested stages", kind: "tex", multiline: true, primary: true, help: SUGGESTED_STAGES_HELP },
  { field: "one_off_instructions", label: "One-off instructions (one per line)", kind: "tex", multiline: true, primary: true, placeholder: "e.g. work in Lorenz gauge; keep to one loop" },
  { field: "suggested_nodes", label: "Suggested nodes", kind: "plain", multiline: true, primary: false },
  { field: "dependencies", label: "Dependencies", kind: "plain", multiline: true, primary: false },
];

/** Parse a target smart-field id `target:<id>:<field>` into its parts, or `null`
 *  when it is not a target field flush (lets a panel hosting other smart-fields
 *  tell them apart). The id is split on ":" with the field as the last segment, so
 *  a target id containing ":" survives the round-trip. */
export function parseTargetFieldId(fieldId: string): { targetId: string; field: string } | null {
  const parts = String(fieldId).split(":");
  if (parts[0] !== "target" || parts.length < 3) {
    return null;
  }
  const field = parts[parts.length - 1];
  const targetId = parts.slice(1, -1).join(":");
  if (!targetId || !(TARGET_SMARTFIELDS as readonly string[]).includes(field)) {
    return null;
  }
  return { targetId, field };
}

/** Coerce a smart-field's raw text to the shape `/target/update` expects: list
 *  fields split per line into a trimmed `string[]`; scalar fields trimmed. */
export function coerceTargetFieldValue(field: string, raw: string): string | string[] {
  return TARGET_LIST_FIELDS.has(field)
    ? raw.split("\n").map((line) => line.trim()).filter(Boolean)
    : raw.trim();
}

/** Normalize the stored ordered decomposition into the independently editable
 *  Stage rows used by the dashboard and wizard. */
export function splitStageRows(lines: readonly string[] | string): string[] {
  const raw = Array.isArray(lines) ? lines : String(lines ?? "").split("\n");
  return raw.map((entry) => String(entry).trim()).filter(Boolean);
}

/** Parse a per-Stage smart-field id `stage:<targetId>:<index>` (the ordered list
 *  mounts one TeX smart-field per row). Split like `parseTargetFieldId` so a target id
 *  containing ":" survives; returns `null` when it is not a Stage-field flush. */
export function parseStageFieldId(fieldId: string): { targetId: string; index: number } | null {
  const parts = String(fieldId).split(":");
  if (parts[0] !== "stage" || parts.length < 3) {
    return null;
  }
  const index = Number(parts[parts.length - 1]);
  const targetId = parts.slice(1, -1).join(":");
  if (!targetId || !Number.isInteger(index) || index < 0) {
    return null;
  }
  return { targetId, index };
}

/** A readiness problem scoped to one field: shown in red at that field's
 *  smart-field status line (`field`) and summarised near the Accept button. */
export interface TargetReadyIssue {
  field: "label" | "deliverables";
  message: string;
}

export interface TargetReadyIssues {
  fieldErrors: TargetReadyIssue[];
  summary: string;
}

/** Structural view of a target for the readiness check — the dashboard's
 *  `TargetRow`s satisfy this shape, so it stays decoupled from the wire type. */
export interface TargetReadyInput {
  id: string;
  label?: string | null;
  deliverables?: readonly string[] | null;
}

/** Validate that a draft target is complete enough to ready + dispatch: it
 *  needs deliverables (something to produce) and a non-empty, unique label (so
 *  it is identifiable). Returns the field-scoped problems, or `null` when ready,
 *  so the caller lights up each offending field plus a summary by the Accept
 *  button. The backend `draft → ready` deliverables gate is the authority; this
 *  is the immediate inline echo, and the sole check for the label. */
export function validateTargetReady(
  target: TargetReadyInput,
  allTargets: readonly TargetReadyInput[]
): TargetReadyIssues | null {
  const fieldErrors: TargetReadyIssue[] = [];
  const label = (target.label ?? "").trim();
  if (!label) {
    fieldErrors.push({ field: "label", message: "Label cannot be empty." });
  } else if (
    allTargets.some(
      (other) =>
        other.id !== target.id &&
        (other.label ?? "").trim().toLowerCase() === label.toLowerCase()
    )
  ) {
    fieldErrors.push({ field: "label", message: "Another target already uses this label." });
  }
  const deliverables = (target.deliverables ?? []).filter((line) => String(line).trim());
  if (deliverables.length === 0) {
    fieldErrors.push({ field: "deliverables", message: "Deliverables cannot be empty." });
  }
  return fieldErrors.length ? { fieldErrors, summary: "Target incomplete" } : null;
}

/** The target-card visual system, shared by the dashboard board and the wizard.
 *  Board-only chrome (drag grips' drop affordances, the Done header) stays in the
 *  dashboard's own stylesheet. */
export function targetEditorStyles(): string {
  return `
    .target-card { border: 1px solid var(--vscode-panel-border); border-radius: 6px; margin: 6px 0; background: var(--vscode-sideBar-background); display: flex; }
    /* Child combinator is load-bearing: KaTeX marks accented glyphs
       (\tilde, \overleftrightarrow, …) with class "accent", so a descendant
       selector would paint the edge bar's background over math in the body. */
    .target-card > .accent { width: 4px; border-radius: 6px 0 0 6px; background: var(--vscode-descriptionForeground); opacity: 0.35; }
    /* Focus blue, not green: green is reserved for inflight (an agent working now). */
    .target-card.active > .accent { background: var(--vscode-focusBorder); opacity: 1; }
    /* min-width:0 lets the body shrink below its content width, so a long
       label ellipsises inside the card instead of widening it. */
    .target-card .body { flex: 1; min-width: 0; padding: 8px 10px; }
    .target-card[data-state="completed"] .body { opacity: 0.7; }
    .target-card[data-state="inflight"] { border-color: var(--vscode-testing-iconPassed); }
    /* An in-flight target with no dispatch in motion, whose loop's closing report
       came back incomplete: orange, since yellow is the draft's and red the blocker's. */
    .target-card[data-marker="incomplete-report"] { border-color: var(--vscode-charts-orange, #d18616); }
    .target-card[data-state="draft"] { border-style: dashed; }
    /* The pills are flex:none, so at a narrow card width they have to wrap
       onto a second line rather than overflow the card's border. */
    .collapsed-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; row-gap: 4px; }
    /* min-width:0 is load-bearing: a flex item defaults to min-width:auto, which
       refuses to shrink below its content width, so the label would push the
       pills past the card edge instead of ellipsising. */
    .collapsed-row .label { font-weight: 600; flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .grip { cursor: grab; color: var(--vscode-descriptionForeground); }
    /* flex:none so the label (min-width:0) absorbs the shrink, not the pills. */
    .pill { font-size: 0.8em; flex: none; }
    .pill.state-draft { background: var(--vscode-editorWarning-foreground); color: var(--vscode-editor-background); }
    .pill.state-ready { background: var(--vscode-button-secondaryBackground); color: var(--vscode-button-secondaryForeground); }
    .pill.state-queued { background: var(--vscode-charts-blue); color: var(--vscode-editor-background); }
    .pill.state-inflight { background: var(--vscode-testing-iconPassed); color: var(--vscode-editor-background); }
    .pill.state-blocked { background: var(--vscode-editorError-foreground); color: var(--vscode-editor-background); }
    .pill.state-completed { background: var(--vscode-descriptionForeground); color: var(--vscode-editor-background); }
    /* Worn in place of the in-flight pill where the loop's closing report came
       back incomplete and no dispatch is in motion. */
    .pill.incomplete-report { background: var(--vscode-charts-orange, #d18616); color: var(--vscode-editor-background); }
    /* Type is a category, not a status: essential wears the strong blue, stretch
       stays an outline. Red/yellow remain reserved for blocked/draft states. */
    .pill.type-essential { background: var(--vscode-charts-blue, var(--vscode-button-background)); color: var(--vscode-editor-background); }
    .pill.type-stretch { color: var(--vscode-descriptionForeground); }
    .expand-toggle { background: none; border: none; color: var(--vscode-foreground); cursor: pointer; }
    .detail { margin-top: 8px; padding-top: 8px; border-top: 1px dashed var(--vscode-panel-border); display: none; }
    .target-card.open .detail { display: block; }
    .detail label { display: block; font-size: 0.82em; color: var(--vscode-descriptionForeground); margin-top: 6px; }
    .detail select { box-sizing: border-box; }
    .detail .actions { display: flex; gap: 6px; margin-top: 10px; flex-wrap: wrap; }
    .detail .actions .target-error { flex-basis: 100%; color: var(--vscode-errorForeground); font-size: 11px; margin-top: 2px; }
    .detail .actions .target-error:empty { display: none; }
    .more-toggle { margin-top: 8px; cursor: pointer; color: var(--vscode-textLink-foreground); user-select: none; font-size: 0.86em; }
    .more-detail { margin-top: 4px; padding-top: 4px; border-top: 1px dotted var(--vscode-panel-border); }
    .pending-edit { margin-top: 10px; padding: 8px; border: 1px solid var(--vscode-editorWarning-foreground); border-radius: 4px; }
    .pending-edit-head { font-size: 0.86em; color: var(--vscode-descriptionForeground); margin-bottom: 4px; }
    .pending-edit-row { font-size: 0.86em; margin-top: 2px; overflow-wrap: anywhere; }
    .pending-edit .actions { margin-top: 8px; }
    /* A revision bump superseded the prior revision's in-flight work: a standing
       notice on the card, not a status line, since the user has to go resolve
       that work. */
    .revision-warning { margin-top: 10px; padding: 8px; border: 1px solid var(--vscode-editorWarning-foreground); border-left-width: 3px; border-radius: 4px; font-size: 0.86em; overflow-wrap: anywhere; }
    .revision-warning-head { color: var(--vscode-editorWarning-foreground); font-weight: 600; margin-bottom: 4px; }
    .revision-warning .actions { margin-top: 8px; }
    .node-chips, .dep-chips { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 4px; }
    .dep.unmet { color: var(--vscode-editorWarning-foreground); cursor: help; }
    .op-picker { margin-top: 4px; }
    .op-picker select { max-width: 100%; }
    .op-chips { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 4px; }
    .op-chip { display: inline-flex; align-items: center; gap: 4px; padding: 1px 4px 1px 7px; border-radius: 10px; background: var(--vscode-badge-background); color: var(--vscode-badge-foreground); font-size: 0.8em; }
    .op-chip.unmet { background: var(--vscode-editorWarning-foreground); color: var(--vscode-editor-background); }
    .op-chip.unknown { background: var(--vscode-editorError-foreground); color: var(--vscode-editor-background); }
    .op-chip .linklike { color: inherit; }
    .op-chip .op-x { cursor: pointer; border: none; background: none; color: inherit; padding: 0 1px; font-size: 1.15em; line-height: 1; opacity: 0.7; }
    .op-chip .op-x:hover { opacity: 1; }
    .op-info { display: inline-flex; align-items: center; justify-content: center; width: 13px; height: 13px; margin-left: 3px; border-radius: 50%; border: 1px solid currentColor; font-size: 9px; font-style: italic; line-height: 1; cursor: help; opacity: 0.5; vertical-align: text-bottom; }
    .op-info:hover { opacity: 0.85; }
    .op-stage-list { margin: 4px 0 0; padding-left: 2em; display: flex; flex-direction: column; gap: 4px; }
    .op-stage { padding-left: 2px; }
    .op-stage .op-sf { min-width: 0; margin: 0; }
    .op-picker .op-add { margin: 0 6px 4px 0; cursor: pointer; }
    /* Add-affordance buttons are quiet chrome, not calls to action. */
    .op-picker button.op-add {
      background: var(--vscode-button-secondaryBackground);
      color: var(--vscode-button-secondaryForeground);
      border-color: var(--vscode-button-secondaryBackground);
      white-space: nowrap;
    }
    .op-artifact-add { display: inline-flex; gap: 4px; margin: 4px 0; vertical-align: middle; }
    .op-artifact-add input { min-width: 12em; }`;
}
