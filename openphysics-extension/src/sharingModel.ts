/**
 * Sharing panel pure logic.
 *
 * The panel is mostly rendering; the decisions worth testing live here,
 * vscode-free: which answers survive a refreshed preview, which choices still
 * need an answer, the two confirmations, the Push preview's summary, and a
 * checkpoint note's edit and its "changed after the Push" marks. The
 * panel's user-facing text is here too, in one table, so the webview receives
 * it whole and it is reviewed in one place.
 */

import { humanizeLabel } from "./labels";
import type {
  SharingCheckpointRow,
  SharingChoice,
  SharingCreatedWith,
  SharingNoteFields,
  SharingOrigin,
  SharingPreview,
  SharingProgress,
  SharingPushPreview,
  SharingTrust,
  SharingTrustPolicy,
  SharingUnitRef,
} from "./types";

/** Where the panel opens: an origin, and the checkpoints to mark in its
 *  history — an arrival item's own list. */
export interface SharingFocus {
  originId?: string;
  checkpoints?: string[];
}

/** Surfaces that abbreviate a checkpoint id show its first 12 characters. */
export const CHECKPOINT_ID_SHOWN = 12;

export function shortCheckpointId(id: string | null | undefined): string {
  return String(id ?? "").slice(0, CHECKPOINT_ID_SHOWN);
}

/** Technical field keys get readable headings. Paths and user-provided names keep their spelling. */
export function sharingFieldLabel(field: string, family?: string): string {
  if (field === "content" && family === "node") return SHARING_TEXT.statementField;
  return /^[a-z][a-z0-9_]*$/.test(field) ? humanizeLabel(field) : field;
}

// The panel's text, in the contract's vocabulary (origin, checkpoint,
// collaborator name, Push, Pull, Move Base, Diff, Revisit). Raw payload values
// are kept in messages to the routes. `{name}` marks a value `fillText`
// substitutes, on the host and in the webview alike.
export const SHARING_TEXT = {
  panelTitle: "OpenPhysics Sharing",
  addShareFolder: "Add share folder…",
  refresh: "Refresh",
  working: "Working…",
  engineDown: "The OpenPhysics engine is not connected.",

  originsHeading: "Origins",
  noOrigins: "No origins attached.",
  available: "available",
  unavailable: "unavailable",
  noFolder: "no folder bound",
  lastSeen: "last read {time}",
  notSeen: "not read yet",
  detach: "Detach…",

  draftHeading: "Where it comes from",
  draftBase: "Built on",
  draftNoBase: "No base in this folder.",
  draftUnavailable: "Draft unavailable.",
  draftAdopted: "Base set {time}",
  draftCompareBase: "Compare with base",
  draftScopeHeading: "Scope for the next Push",
  draftScopeExtras: "Include with your research",
  draftScopeResearch: "Research and the selected personal material",
  researchOnly: "Research only",
  scopeKeys: {
    preferences: "Preferences",
    user_notes: "Your notes",
    main_agent: "Assistant workspace",
    restricted_literature: "Do-not-build-on literature",
    presentation: "Layout and view state",
    bookkeeping: "Other share folders’ drafts",
  },
  pendingHeading: "Sources in your draft",
  noPending: "No other sources in this draft.",
  oneDraftSource: "1 source in your draft",
  draftSourceCount: "{count} sources in your draft",
  draftSourcePrompt: "Review the recorded decisions before preparing a Push.",
  draftPull: "Pull recorded in draft",
  draftPullHelp: "The Pull reviewed this checkpoint within the chosen scope and could accept or reject individual changes.",
  draftCarried: "Carried items in draft",
  draftCarriedHelp: "The draft records specific items carried forward from this checkpoint.",
  draftScopeRemaining: "Personal material not yet pushed",
  draftScopeRemainingHelp: "The research state has been pushed. A later Push can include the personal material that remains in the draft.",
  draftSourceTime: "Recorded {time}",
  draftSourceDetails: "{decisions} for {checkpoint}",
  draftOneDecision: "1 recorded decision",
  draftDecisionCount: "{count} recorded decisions",
  draftRevisited: "Decisions revisited",
  lineageBuiltOn: "Built on",
  lineagePulled: "Reviewed in Pull",
  lineageCarried: "Carried from",
  lineageInHistory: "In your history",
  lineageOutsideHistory: "Outside base and Pull history",
  lineageUnknown: "History incomplete",
  lineageInHistoryHelp: "This checkpoint is connected to your workspace through bases or whole-checkpoint Pulls. A Pull can reject individual changes, and some material may still be available to Pull.",
  lineageOutsideHistoryHelp: "No chain of bases or whole-checkpoint Pulls connects this checkpoint to your workspace. Individual results or files may still have come from it.",
  lineageUnknownHelp: "Some checkpoint history needed to trace bases and whole-checkpoint Pulls is missing.",
  base: "Base",
  noBase: "none",
  scopeHeading: "Scope",

  checkpointsHeading: "Checkpoints",
  noCheckpoints: "No checkpoints in this origin.",
  checkpointIdCopied: "Checkpoint ID copied.",
  copyFullId: "Copy full ID",
  parents: "parents",
  noParents: "none",

  // The versions a checkpoint was pushed with (`created_with`); no extension
  // where a bare CLI run pushed it.
  createdWith: "pushed with engine {backend}, extension {frontend}",
  createdWithBackend: "pushed with engine {backend}",

  // A checkpoint whose database was changed outside OpenPhysics (ruling R63):
  // the badge on its row, the heading over the other checkpoints a preview
  // read so, the button answering the question an apply puts, and the notice
  // after a no. The warning's own text is the engine's.
  databaseModified: "changed outside OpenPhysics",
  modifiedReads: "Also read, changed outside OpenPhysics:",
  loadModified: "Load anyway",
  notLoaded: "{operation} of {checkpoint} not applied.",
  pull: "Pull",
  moveBase: "Move Base",
  diff: "Diff",
  provenance: "provenance",

  // Answer resolution: the button and status while edited answers are sent
  // to the engine, and the line when they wait to be.
  updatePreview: "Update preview",
  updatingPreview: "Updating the preview…",
  previewNeedsUpdating: "Answers changed; update the preview to see what they do.",
  // A Pull or Move Base preview lives in the engine's memory and goes when it
  // restarts.
  previewLost: "The engine restarted; the {operation} preview of {checkpoint} is gone. Prepare it again.",
  locateFolder: "Locate folder…",
  restoreWorkspace: "Restore workspace",
  restoreWorkspaceAction: "Restore workspace…",
  restoreConfirm: "Restore this workspace from checkpoint {checkpoint}? This needs a fresh workspace: no research state, no other origin attached.",
  restored: "Restored from checkpoint {checkpoint}.",
  restoredWithOthers: "Restored from checkpoint {checkpoint}; attach the other origins' folders to use their drafts.",
  closeInspection: "Close inspection",
  researchAndEvidence: "Research and evidence",
  findRecord: "Find a record",
  findRecordPlaceholder: "Label, family or identity",
  browseContents: "Browse contents",
  bytes: "{size} bytes",
  binaryContent: "binary content",
  inspectionLimit: "content exceeds the inspection limit",
  recordCount: "{count} records",
  firstRecords: "showing first 100; narrow the search",
  inspectionTitle: "Checkpoint {checkpoint} · {detail}",
  contents: "contents",

  // The inspection view beside the panel: its editor tab, a comparison's
  // folded fields, a file whose bytes it cannot show, a choice the preview no
  // longer offers, the units a record refers to, and line endings that differ.
  inspectionPanelTitle: "Inspect {name}",
  inspectionEmpty: "Select a name in the Sharing panel to inspect it.",
  agreeingFields: "{count} fields agree",
  undecidedFields: "{count} other fields differ; this choice does not decide them",
  versionsAgree: "The versions agree.",
  contentUnavailable: "Contents not shown: the file changed after the preview was prepared, or it is too large to show.",
  retiredInspection: "This choice is no longer offered: the preview was applied or discarded, or no longer asks it.",
  earlierComparison: "Shown from the earlier preview: reading the comparison again failed.",
  refersTo: "Refers to",
  lineEndings: "The versions' line endings differ.",
  loadingContents: "Loading contents…",
  previewContents: "Contents compared by this preview.",
  retiredPreviewInspection: "This inspection belongs to a preview that is no longer shown.",
  previewResult: "Preview result",
  previewHeldContents: "Contents held by this preview.",
  absentSide: "Absent from this side.",
  browseEvidence: "Browse checkpoint evidence",
  absentCheckpoint: "Absent from this checkpoint.",
  currentWorkspace: "Current workspace",
  relatedEvidence: "Related evidence and records",
  unfinishedPush: "Unfinished Push",

  previewHeading: "Preview",
  previewTitle: "{operation} of {checkpoint}",

  // Names. A side is its collaborator name and its checkpoint; a checkpoint is
  // its note's label with its first characters, or those alone without one.
  sideName: "{collaborator} · {checkpoint}",
  checkpointNamed: "{label} ({id})",

  // The preview's summary, below its choices and collapsed.
  summaryHeading: "Summary",

  // What a keep-both leaves: the two copies' names on the choice, the field
  // naming a node's incoming copy, each label rename and substitution of the
  // summary in words, and a unit of the reader's the result gives another
  // label, on its choice and in the summary.
  keptBoth: "Your {workspace} keeps its name; the incoming copy is {copy}.",
  copyName: "Name of the incoming copy",
  renameHeld: "{from} from {side} arrives as {to}; your {holder} keeps its name.",
  renameArrives: "{from} from {side} arrives as {to}.",
  renameYours: "Your {from} becomes {to}.",
  becomes: "Your {name} becomes {label}.",
  // A choice that left the plan above the choice answered keeps its row.
  choiceGone: "no longer asked",
  keepBothWithheld: "Not available for this file: OpenPhysics cannot share a copy of it under another name, so only one version is kept.",
  substitutionContinues: "{from} from {side} continues your {to}.",
  substitutionArrives: "{from} from {side} arrives as {to}.",
  compared: "compared against",
  ambiguous: "ambiguous",
  carried: "carried",
  trustPolicy: "When reviews differ",
  preferSource: "preferred source",
  // The trust policies by design section 7's names.
  policies: {
    higher: "Higher trust",
    lower: "Lower trust",
    prefer_source: "Prefer a source",
    individual: "Review individually",
  } as Record<string, string>,
  preparePolicy: "Prepare again",
  listHeading: "{title} ({count})",
  trustHeading: "Review and trust",
  selectedSide: "selected",
  candidates: "candidates",
  applies: "applies",
  locked: "locked",
  concern: "concern",
  concerns: "concerns",
  nonOrderedHeading: "Non-ordered values",
  renamesHeading: "Label renames",
  substitutionsHeading: "Substitutions",
  removalsHeading: "Removals",
  deletionsHeading: "Deletions",
  writesHeading: "Writes",
  choicesHeading: "Choices",
  unresolved: "unresolved",
  reviewChoices: "Review choices",
  needsYourDecision: "Needs your decision",
  yourDecisions: "Your decisions",
  alreadySelected: "Already selected",
  decisionFields: "This choice covers {fields}.",
  statementField: "Statement",
  reviewNoChoices: "No decisions to make",
  reviewNext: "Next decision",
  reviewReady: "Ready to apply",
  reviewEvidenceLoading: "Reading the held versions…",
  reviewEvidenceRetry: "Retry comparison",
  reviewEvidenceUnavailable: "No held versions are available for this choice.",
  reviewEvidenceWaiting: "Refreshing the held comparison…",
  reviewBack: "Lineage",
  reviewSummary: "Plan summary",
  reviewDefault: "default",
  reviewRendered: "Rendered",
  reviewSource: "Source",
  reviewComparison: "Comparison version",
  reviewRelated: "Related records",
  reviewInspectVersion: "Inspect version",
  reviewInspectMember: "Inspect member",
  reviewDoesNotApply: "Review belongs to a different version",
  reviewHeldWorkspace: "Workspace at preview",
  reviewMembers: "Members",
  reviewEmptyDirectory: "Empty directory",
  reviewOtherFields: "Other fields ({count})",
  reviewKinds: {
    addition: "Addition", update: "Update", alternatives: "Alternatives", field: "Field",
    relationship: "Relationship", non_ordered: "Non-ordered value", removal: "Removal", lock: "Lock",
    review: "Review state", label: "Copy name", support: "Required support", overlap: "Overlapping papers",
  } as Record<string, string>,
  reviewQuestions: {
    addition: "Include this record?", update: "Which version should be used?",
    alternatives: "Which versions should be kept?", field: "Which field value should be used?",
    relationship: "Which relationship should be used?", non_ordered: "Which value should be used?",
    removal: "Keep this unit or remove it?", lock: "Which lock state should be used?",
    review: "Which review state should be used?", label: "What should the copy be called?",
    support: "How should this requirement be resolved?", overlap: "Use this edition for the workspace paper?",
  } as Record<string, string>,
  reviewDock: {
    moreChanges: "+{count} more",
    noChanges: "No writes or deletions",
    otherQuestion: "Which answer should be used?",
    trustHints: {
      higher: "Selects the highest applicable review state.",
      lower: "Selects the lowest applicable review state.",
      prefer_source: "Uses the chosen source’s review state when it applies. Otherwise uses Higher trust.",
      individual: "Asks you to choose when applicable review states differ.",
    } as Record<string, string>,
    unnamedSource: "the incoming checkpoint",
    numberedSource: "{source} ({number})",
    version: { label: "Use {source}’s version", hint: "Take the incoming content." },
    keepWorkspace: { label: "Keep workspace", hint: "Use your current version." },
    sourceOptions: {
      addition: { label: "Include from {source}", hint: "Add this record." },
      field: { label: "Use {source}’s value", hint: "Take the incoming value." },
      relationship: { label: "Use {source}’s proposal", hint: "Use the proposed relationships." },
      non_ordered: { label: "Use {source}’s value", hint: "Take the incoming value." },
      lock: { label: "Use {source}’s lock", hint: "Take the incoming lock state." },
      review: { label: "Use {source}’s review", hint: "Take the incoming review state." },
      support: { label: "Include from {source}", hint: "Bring in the required record." },
      overlap: { label: "Use {source}’s edition", hint: "Update the workspace paper." },
    } as Record<string, { label: string; hint: string }>,
    workspaceOptions: {
      addition: { label: "Skip addition", hint: "Leave this record out." },
      field: { label: "Keep workspace value", hint: "Keep the current value." },
      relationship: { label: "Keep workspace links", hint: "Keep the current relationships." },
      non_ordered: { label: "Keep workspace value", hint: "Keep the current value." },
      lock: { label: "Keep workspace lock", hint: "Keep the current lock state." },
      review: { label: "Keep workspace review", hint: "Keep the current review state." },
      overlap: { label: "Keep workspace edition", hint: "Skip the incoming edition." },
    } as Record<string, { label: string; hint: string }>,
    answerOptions: {
      keep_both: { label: "Keep both", hint: "Keep yours and add a copy." },
      kept_flagged: { label: "Keep and flag", hint: "Flag the removal concern." },
      deleted: { label: "Remove", hint: "Delete this workspace record." },
      suffix: { label: "Use suggested name", hint: "Use the name in the plan." },
      include: { label: "Include support", hint: "Bring in the required record." },
      exclude: { label: "Skip change", hint: "Skip the dependent change." },
    } as Record<string, { label: string; hint: string }>,
    keepRecord: { label: "Keep", hint: "Record the removal decision." },
    otherAnswer: "Select this answer for the plan.",
  },
  reviewOptionNames: {
    workspace: "Workspace", keep_both: "Keep both", kept_flagged: "Keep and flag", deleted: "Remove",
    suffix: "Use suggested name", include: "Include", exclude: "Exclude",
  } as Record<string, string>,

  // A plan names each set of answers that conflict; none of them applies, and
  // each of their choices is shown open with the mark below until it is
  // answered again.
  conflictsHeading: "Conflicting answers; none of them applies. Answer each set again:",
  conflicting: "conflicts",

  labelAnswer: "label",
  apply: "Apply",
  discard: "Discard",
  openCount: "{count} unanswered",

  // Revisit is a choice within a Pull: the Pull preview, and the already-covered
  // answer an ordinary repeat Pull gets, offer to prepare the Pull again as one.
  revisit: "Revisit",
  revisitHint: "Offer this checkpoint's material again, setting aside the decisions recorded for it.",
  covered: "Nothing to pull: this checkpoint is already covered.",

  // Running agents (R51). Every Pull and Move Base preview carries the first
  // sentence; one taken while a Goal is in flight or a main session is in a
  // turn says so emphatically and names them.
  agentsWarning: "Make sure no agents are running while this {operation} is applied.",
  agentsRunning: "Agents are running. Stop them, and make sure none are running while this {operation} is applied:",
  agentsGoal: "Goal {label} ({id}), in flight",
  agentsSession: "Main session {id}, in a turn",

  pushHeading: "Push",
  collaboratorName: "Collaborator name",
  preparePush: "Prepare Push",
  pushPreviewTitle: "Push of {checkpoint}",
  confirmPush: "Push…",
  retryPush: "Retry Push",
  attempt: "attempt",
  state: "state",
  folder: "folder",
  transport: "transport",
  notReported: "not reported",
  units: "units",
  files: "files",
  directories: "directories",
  contributions: "contributions",
  pushedTitle: "Pushed {checkpoint}",

  diffHeading: "Diff",
  diffTitle: "{left} → {right}",
  noDifferences: "No differences.",

  warningsHeading: "Warnings",

  operations: { pull: "Pull", move_base: "Move Base" } as Record<string, string>,

  // Host-side notices, after an operation answers.
  applied: "{operation} of {checkpoint} applied.",
  attached: "Attached \"{label}\".",
  created: "Created \"{label}\".",
  detached: "Detached \"{label}\".",

  // The native dialogs the host opens.
  addFolderDialogTitle: "Select a share folder",
  addFolderOpenLabel: "Add share folder",
  locateDialogTitle: "Locate the origin folder",
  locateOpenLabel: "Use this folder",
  createSetupTitle: "Create share folder",
  createLabelPrompt: "This folder has no share set up. Enter a label for the new share.",
  createAudiencePrompt: "Choose an audience to create the share folder",
  detachConfirm: "Detach origin \"{label}\"?",
  detachButton: "Detach",
  pushConfirm: "Push checkpoint {checkpoint} to \"{label}\"?",
  pushPermanence: "The pushed research snapshot is permanent. You can edit its title and message later.",
  pushFolderAccess: "Anyone with access to this folder can read this checkpoint.",
  pushPartialScope: "A limited scope may leave contributions for a later Push.",
  pushButton: "Push",

  // A checkpoint's note is its label and message; a field set after the Push
  // is marked with who set it. The Push dialog carries the two fields, and the
  // checkpoint view edits them under the remembered collaborator name.
  noteLabel: "Label",
  noteMessage: "Message",
  editNote: "Edit note…",
  noteHeading: "Note of {checkpoint}",
  saveNote: "Save note",
  cancelNote: "Cancel",
  editedAfterPush: "edited after the Push by {name}",
  clearedAfterPush: "{field} cleared after the Push by {name}",
  noteSaved: "Note of {checkpoint} saved.",

  // The working line names the stage the panel's own operation is in, with its
  // counter where the stage has one; `{detail}` is the checkpoint being read,
  // by its first 12 characters. The same text the CLI prints for each stage.
  stages: {
    capturing: "Capturing the workspace",
    building: "Building the checkpoint's database",
    confirming: "Confirming the Push",
    writing_objects: "Writing the checkpoint's files into the origin",
    verifying: "Verifying the files in the origin",
    writing_checkpoint: "Writing the checkpoint",
    recording: "Recording the Push in the draft",
    materializing: "Reading checkpoint {detail}",
    comparing: "Comparing",
    planning: "Planning the changes",
    staging: "Staging files",
    committing: "Committing the research state",
    finishing: "Placing files",
  } as Record<string, string>,
  progressCount: "{stage} ({done}/{total})",
};

/** Substitute `{name}` markers from `values`; a marker without a value stays. */
export function fillText(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{(\w+)\}/g, (marker, name: string) =>
    Object.prototype.hasOwnProperty.call(values, name) ? String(values[name]) : marker
  );
}

/**
 * The progress of the panel's own request, from a snapshot of its origin: the
 * snapshot where it is active and carries the request's id, otherwise null — an
 * operation of another client's, or none, is not the panel's to name.
 */
export function ownProgress(
  progress: SharingProgress | null | undefined,
  requestId: string
): SharingProgress | null {
  if (
    !progress?.active
    || progress.client_request_id !== requestId
    || typeof progress.stage !== "string"
  ) {
    return null;
  }
  return progress;
}

/** The working line for a stage: its text, what it names, and its counter. */
export function progressLine(
  progress: Pick<SharingProgress, "stage" | "done" | "total" | "detail">
): string {
  const stage = String(progress.stage ?? "");
  const detail = String(progress.detail ?? "");
  const named = fillText(SHARING_TEXT.stages[stage] ?? stage, {
    detail: stage === "materializing" ? shortCheckpointId(detail) : detail,
  }).trim();
  if (typeof progress.done === "number" && typeof progress.total === "number") {
    return fillText(SHARING_TEXT.progressCount, {
      stage: named,
      done: progress.done,
      total: progress.total,
    });
  }
  return named;
}

export type NoteField = "label" | "message";

/** Who changed a note field after the Push: its `_changed_by` where its time is
 *  later than the checkpoint's `created_at`, otherwise null. A field the Push
 *  itself set carries the manifest's own time, so it is never marked. */
export function changedAfterPush(
  row: Pick<SharingCheckpointRow, "created_at" | "note">,
  field: NoteField
): string | null {
  const at = row.note?.[`${field}_changed_at`];
  if (!row.created_at || !at || at <= row.created_at) {
    return null;
  }
  return row.note[`${field}_changed_by`] ?? "";
}

/** Each checkpoint's marks, by id: who changed each field after the Push. */
export function noteMarks(
  rows: ReadonlyArray<Pick<SharingCheckpointRow, "checkpoint_id" | "created_at" | "note">>
): Record<string, Record<NoteField, string | null>> {
  const marks: Record<string, Record<NoteField, string | null>> = {};
  for (const row of rows) {
    marks[row.checkpoint_id] = {
      label: changedAfterPush(row, "label"),
      message: changedAfterPush(row, "message"),
    };
  }
  return marks;
}

/** A note field's text as the editor's own field holds it (the HTML value
 *  rules): the label's single-line input drops line breaks, and the message's
 *  textarea turns CRLF and CR into LF. */
function shownInEditor(field: NoteField, text: string): string {
  return field === "label" ? text.replace(/[\r\n]/g, "") : text.replace(/\r\n?/g, "\n");
}

/** The fields a note edit sends: each whose typed text differs from the text
 *  its field showed when the editor opened on the note, both stripped as the
 *  route strips them. An untouched field is left out, so its time and name
 *  stay as they are; an emptied one clears. */
export function noteChanges(
  opened: Readonly<Record<NoteField, string>>,
  typed: Readonly<Record<NoteField, string>>
): SharingNoteFields {
  const fields: SharingNoteFields = {};
  for (const field of ["label", "message"] as const) {
    const text = String(typed[field] ?? "").trim();
    if (text !== shownInEditor(field, opened[field]).trim()) {
      fields[field] = text;
    }
  }
  return fields;
}

/** The label and message a Push preview carries: each typed one, stripped,
 *  where it is not empty. */
export function pushNoteFields(label: unknown, message: unknown): SharingNoteFields {
  const fields: SharingNoteFields = {};
  const typedLabel = String(label ?? "").trim();
  const typedMessage = String(message ?? "").trim();
  if (typedLabel) {
    fields.label = typedLabel;
  }
  if (typedMessage) {
    fields.message = typedMessage;
  }
  return fields;
}

/** The trust policies a preview can be prepared under, in the order offered. */
export const TRUST_POLICIES: SharingTrustPolicy[] = ["higher", "lower", "prefer_source", "individual"];

export function isTrustPolicy(value: unknown): value is SharingTrustPolicy {
  return typeof value === "string" && (TRUST_POLICIES as string[]).includes(value);
}

/** The trust a preview is prepared again under: the policy, and the preferred
 *  side only under `prefer_source`, where it is required. Undefined for a
 *  request that names neither a policy nor, under `prefer_source`, a side. */
export function trustRequest(policy: unknown, preferSource: unknown): SharingTrust | undefined {
  if (!isTrustPolicy(policy)) {
    return undefined;
  }
  if (policy !== "prefer_source") {
    return { policy };
  }
  const side = typeof preferSource === "string" ? preferSource.trim() : "";
  return side ? { policy, prefer_source: side } : undefined;
}

/** The user-facing name of an operation a preview names. */
export function operationName(operation: string): string {
  return SHARING_TEXT.operations[operation] ?? operation;
}

/** The modal put to the user before an origin is detached. */
export function detachConfirmationMessage(origin: Pick<SharingOrigin, "label" | "origin_id">): string {
  return fillText(SHARING_TEXT.detachConfirm, { label: origin.label || origin.origin_id });
}

/** The modal put to the user before a previewed Push is published: the
 *  checkpoint by the label its note will carry, where the Push gives one. */
export function pushConfirmationMessage(
  origin: Pick<SharingOrigin, "label" | "origin_id"> | undefined,
  preview: Pick<SharingPushPreview, "checkpoint_id" | "origin_id">,
  label?: string
): string {
  return fillText(SHARING_TEXT.pushConfirm, {
    checkpoint: checkpointName(preview.checkpoint_id, label),
    label: origin?.label || origin?.origin_id || preview.origin_id,
  });
}

/**
 * The answers a refreshed preview keeps: those whose choice id survived and
 * whose refreshed choice still carries the answer as its `selected`.
 *
 * The daemon reuses an answer only where its choice still decides the same
 * inputs, and applies it into the refreshed plan; an answer it dropped comes
 * back as the default or null. Keeping an answer the refresh dropped would
 * install a decision made against inputs that have since moved, so the panel
 * keeps exactly what the refresh kept.
 */
export function reconcileAnswers(
  answers: Readonly<Record<string, string>>,
  refreshed: Pick<SharingPreview, "choices">
): Record<string, string> {
  const selected = new Map(refreshed.choices.map((choice) => [choice.choice_id, choice.selected]));
  const kept: Record<string, string> = {};
  for (const [choiceId, answer] of Object.entries(answers)) {
    if (selected.has(choiceId) && selected.get(choiceId) === answer) {
      kept[choiceId] = answer;
    }
  }
  return kept;
}

/** The unresolved choices the user has not answered yet, in the preview's order. */
export function openChoiceIds(
  preview: Pick<SharingPreview, "unresolved">,
  answers: Readonly<Record<string, string>>
): string[] {
  return preview.unresolved.filter((choiceId) => !String(answers[choiceId] ?? "").trim());
}

/** Whether an answer is one the choice accepts: a label choice takes any
 *  non-empty label, every other choice one of its options. */
export function acceptsAnswer(
  choice: Pick<SharingChoice, "kind" | "options">,
  answer: string
): boolean {
  if (!answer.trim()) {
    return false;
  }
  return choice.kind === "label" || choice.options.includes(answer);
}

export interface PushPreviewSummary {
  /** The `full` provenance entries' sources, in manifest order. */
  parents: string[];
  /** The `units` provenance entries: each source and how many units it lists. */
  contributions: Array<{ source: string; units: number }>;
  units: number;
  files: number;
  directories: number;
}

/** What a previewed Push publishes: its sources from its manifest, and the
 *  units, files and directories its database holds from the preview's counts. */
export function pushPreviewSummary(
  preview: Pick<SharingPushPreview, "manifest" | "counts">
): PushPreviewSummary {
  const provenance = preview.manifest?.provenance ?? [];
  const counts = preview.counts;
  return {
    parents: provenance.filter((entry) => entry.kind === "full").map((entry) => entry.source),
    contributions: provenance
      .filter((entry) => entry.kind === "units")
      .map((entry) => ({ source: entry.source, units: entry.units?.length ?? 0 })),
    units: counts?.units ?? 0,
    files: counts?.files ?? 0,
    directories: counts?.directories ?? 0,
  };
}

/** Each checkpoint's line naming the versions it was made with, by id; null
 *  where its manifest does not say. */
export function createdWithTexts(
  rows: ReadonlyArray<Pick<SharingCheckpointRow, "checkpoint_id" | "created_with">>
): Record<string, string | null> {
  const texts: Record<string, string | null> = {};
  for (const row of rows) {
    texts[row.checkpoint_id] = createdWithText(row.created_with);
  }
  return texts;
}

/** The line naming the versions a checkpoint was made with, or null where its
 *  manifest does not say. */
export function createdWithText(createdWith: SharingCreatedWith | null | undefined): string | null {
  if (!createdWith || typeof createdWith.backend !== "string") {
    return null;
  }
  return createdWith.frontend
    ? fillText(SHARING_TEXT.createdWith, {
        backend: createdWith.backend,
        frontend: createdWith.frontend,
      })
    : fillText(SHARING_TEXT.createdWithBackend, { backend: createdWith.backend });
}

/** A checkpoint as the panel names it: its note's label with its first
 *  characters, or those alone where it has no label. */
export function checkpointName(id: string | null | undefined, label?: string | null): string {
  const short = shortCheckpointId(id);
  return label?.trim()
    ? fillText(SHARING_TEXT.checkpointNamed, { label: label.trim(), id: short })
    : short;
}

/** Each listed checkpoint's note label, by id, where it has one. */
export function checkpointLabels(
  rows: ReadonlyArray<Pick<SharingCheckpointRow, "checkpoint_id" | "note">>
): Record<string, string> {
  const labels: Record<string, string> = {};
  for (const row of rows) {
    const label = row.note?.label?.trim();
    if (label) {
      labels[row.checkpoint_id] = label;
    }
  }
  return labels;
}

/**
 * The order the shown preview's choices keep while it is shown.
 *
 * A preview first shown lists its unresolved choices first, each group in the
 * preview's order. Afterwards a choice keeps its place. One no longer offered
 * keeps it where it stood above `answered`, the choice answered last, or is
 * one of `retained`, and leaves it otherwise. One a resolution raised is
 * placed directly beneath the shown choice naming its unit — as its own unit,
 * as the unit a `support:` choice names beside it, or as a copy its
 * `keep_both` keeps — and where none does, beneath `answered`, or last where
 * that is not shown. Choices raised beneath one choice keep the preview's
 * order.
 */
export function arrangeChoices(
  order: readonly string[],
  preview: Pick<SharingPreview, "choices" | "unresolved">,
  answered: string | null,
  retained: ReadonlySet<string> = new Set()
): string[] {
  const ids = preview.choices.map((choice) => choice.choice_id);
  if (!order.length) {
    const open = new Set(preview.unresolved);
    return [...ids.filter((id) => open.has(id)), ...ids.filter((id) => !open.has(id))];
  }
  const offered = new Set(ids);
  const known = new Set(order);
  const answeredAt = answered ? order.indexOf(answered) : -1;
  const kept = order.filter((id, index) => offered.has(id) || retained.has(id) || index <= answeredAt);
  const byId = new Map(preview.choices.map((choice) => [choice.choice_id, choice]));
  const same = (a: SharingUnitRef | null | undefined, b: SharingUnitRef | null | undefined) =>
    !!a && !!b && a.family === b.family && a.id === b.id;
  const naming = (raised: SharingChoice): string | undefined => kept.find((id) => {
    const shown = byId.get(id);
    return !!shown && (same(shown.unit, raised.unit) || same(shown.unit, raised.related) ||
      (shown.copies ?? []).some((copy) => same(copy, raised.unit)));
  });
  const result = [...kept];
  const beneath = new Map<string, string>();
  for (const id of ids.filter((choice) => !known.has(choice))) {
    const anchor = naming(byId.get(id)!) ?? (answered && kept.includes(answered) ? answered : undefined);
    if (anchor === undefined) {
      result.push(id);
      continue;
    }
    let at = result.indexOf(anchor) + 1;
    while (at < result.length && beneath.get(result[at]) === anchor) {
      at += 1;
    }
    result.splice(at, 0, id);
    beneath.set(id, anchor);
  }
  return result;
}

export interface DiffRun<T> {
  kind: "equal" | "delete" | "insert";
  items: T[];
}

/**
 * The shortest edit turning `a` into `b`, as runs of equal, deleted and
 * inserted items: the common prefix and suffix first, then Myers' O(ND)
 * search over what lies between. Where more than `limit` edits separate the
 * middles, the middle of `a` is deleted and the middle of `b` inserted whole.
 */
export function diffSequence<T>(a: readonly T[], b: readonly T[], limit = 2000): DiffRun<T>[] {
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) {
    start += 1;
  }
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) {
    endA -= 1;
    endB -= 1;
  }
  const runs: DiffRun<T>[] = [];
  appendRun(runs, "equal", a.slice(0, start));
  for (const step of editsBetween(a.slice(start, endA), b.slice(start, endB), limit)) {
    appendRun(runs, step.kind, [step.item]);
  }
  appendRun(runs, "equal", a.slice(endA));
  return runs;
}

function appendRun<T>(runs: DiffRun<T>[], kind: DiffRun<T>["kind"], items: readonly T[]): void {
  if (!items.length) {
    return;
  }
  const last = runs[runs.length - 1];
  if (last && last.kind === kind) {
    last.items.push(...items);
  } else {
    runs.push({ kind, items: [...items] });
  }
}

/** Myers' search, one edit per item; `trace[d]` holds the furthest reach of
 *  each diagonal `-d..d` after `d` edits, from which the path is read back. */
function editsBetween<T>(
  a: readonly T[],
  b: readonly T[],
  limit: number
): Array<{ kind: DiffRun<T>["kind"]; item: T }> {
  const n = a.length;
  const m = b.length;
  const whole = () => [
    ...a.map((item) => ({ kind: "delete" as const, item })),
    ...b.map((item) => ({ kind: "insert" as const, item })),
  ];
  if (!n || !m) {
    return whole();
  }
  const max = n + m;
  const reach = new Int32Array(2 * max + 2);
  const trace: Int32Array[] = [];
  for (let d = 0; d <= Math.min(max, limit); d += 1) {
    for (let k = -d; k <= d; k += 2) {
      let x = k === -d || (k !== d && reach[max + k - 1] < reach[max + k + 1])
        ? reach[max + k + 1]
        : reach[max + k - 1] + 1;
      let y = x - k;
      while (x < n && y < m && a[x] === b[y]) {
        x += 1;
        y += 1;
      }
      reach[max + k] = x;
      if (x >= n && y >= m) {
        trace.push(reach.slice(max - d, max + d + 1));
        return readBack(trace, a, b);
      }
    }
    trace.push(reach.slice(max - d, max + d + 1));
  }
  return whole();
}

function readBack<T>(
  trace: Int32Array[],
  a: readonly T[],
  b: readonly T[]
): Array<{ kind: DiffRun<T>["kind"]; item: T }> {
  const steps: Array<{ kind: DiffRun<T>["kind"]; item: T }> = [];
  let x = a.length;
  let y = b.length;
  for (let d = trace.length - 1; d > 0; d -= 1) {
    const before = trace[d - 1];
    const at = (k: number) => before[k + d - 1];
    const k = x - y;
    const down = k === -d || (k !== d && at(k - 1) < at(k + 1));
    const fromK = down ? k + 1 : k - 1;
    const fromX = at(fromK);
    const turnX = down ? fromX : fromX + 1;
    while (x > turnX) {
      x -= 1;
      y -= 1;
      steps.push({ kind: "equal", item: a[x] });
    }
    if (down) {
      y -= 1;
      steps.push({ kind: "insert", item: b[y] });
    } else {
      x -= 1;
      steps.push({ kind: "delete", item: a[x] });
    }
  }
  while (x > 0) {
    x -= 1;
    steps.push({ kind: "equal", item: a[x] });
  }
  return steps.reverse();
}

/** A run of a text, marked where the other version lacks it. */
export interface TextSegment {
  text: string;
  mark?: "removed" | "added";
}

/** One line of a compared text: marked where it changed, its words marked
 *  where they did. */
export interface TextLine {
  mark?: "removed" | "added";
  segments: TextSegment[];
}

/** The words, runs of white space and single other characters of a line. */
function words(line: string): string[] {
  return line.match(/\s+|[\p{L}\p{N}_]+|[^\s\p{L}\p{N}_]/gu) ?? [];
}

/** A line of the `mark` side: the runs `side` keeps unmarked, the rest marked. */
function markedLine(runs: DiffRun<string>[], side: "delete" | "insert", mark: "removed" | "added"): TextLine {
  const segments: TextSegment[] = [];
  for (const run of runs) {
    if (run.kind !== "equal" && run.kind !== side) {
      continue;
    }
    const text = run.items.join("");
    const marked = run.kind === side ? mark : undefined;
    const last = segments[segments.length - 1];
    if (last && last.mark === marked) {
      last.text += text;
    } else {
      segments.push(marked ? { text, mark: marked } : { text });
    }
  }
  return { mark, segments };
}

/** The way each line of a text ends: `\r\n`, `\n`, or nothing for its last. */
function lineEnds(text: string): string[] {
  return [...text.matchAll(/\r?\n|$/g)].map((match) => match[0]);
}

/**
 * Two versions of a text compared line by line, and word by word within each
 * pair of lines that changed: the left version with what the right lacks
 * marked `removed`, the right with what the left lacks marked `added`. Lines
 * are compared whatever ends them; `lineEndings` says where a line the two
 * versions share ends one way in one and the other way in the other.
 */
export function compareText(
  left: string, right: string
): { left: TextLine[]; right: TextLine[]; lineEndings: boolean } {
  const lines = (text: string) => text.split(/\r?\n/);
  const runs = diffSequence(lines(left), lines(right));
  const ends = [lineEnds(left), lineEnds(right)];
  const at = [0, 0];
  const result = { left: [] as TextLine[], right: [] as TextLine[], lineEndings: false };
  const plain = (line: string): TextLine => ({ segments: [{ text: line }] });
  for (let i = 0; i < runs.length; i += 1) {
    if (runs[i].kind === "equal") {
      for (const line of runs[i].items) {
        const [mine, theirs] = [ends[0][at[0]++], ends[1][at[1]++]];
        result.lineEndings = result.lineEndings || (mine !== theirs && mine !== "" && theirs !== "");
        result.left.push(plain(line));
        result.right.push(plain(line));
      }
      continue;
    }
    const removed: string[] = [];
    const added: string[] = [];
    while (i < runs.length && runs[i].kind !== "equal") {
      at[runs[i].kind === "delete" ? 0 : 1] += runs[i].items.length;
      (runs[i].kind === "delete" ? removed : added).push(...runs[i].items);
      i += 1;
    }
    i -= 1;
    for (let j = 0; j < Math.max(removed.length, added.length); j += 1) {
      if (j < removed.length && j < added.length) {
        const changes = diffSequence(words(removed[j]), words(added[j]), 500);
        result.left.push(markedLine(changes, "delete", "removed"));
        result.right.push(markedLine(changes, "insert", "added"));
      } else if (j < removed.length) {
        result.left.push({ mark: "removed", segments: [{ text: removed[j], mark: "removed" }] });
      } else {
        result.right.push({ mark: "added", segments: [{ text: added[j], mark: "added" }] });
      }
    }
  }
  return result;
}

/** One field of compared records: whether every version agrees, and each
 *  version's value as text, `present` false where that version lacks the
 *  field, with its lines marked where the versions differ; `lineEndings`
 *  where two versions end their lines differently. */
export interface FieldComparison {
  field: string;
  same: boolean;
  values: Array<{ present: boolean; text: string; lines?: TextLine[] }>;
  lineEndings?: boolean;
}

/** Records compared: the fields that differ, those of them `decided` leading
 *  and the rest in `undecided`, and the fields that agree. */
export interface RecordComparison {
  differing: FieldComparison[];
  undecided: FieldComparison[];
  agreeing: FieldComparison[];
}

/** The fields an inspection lists first, in this order; the rest follow by name. */
const FIRST_FIELDS = [
  "label", "title", "handle", "path", "description", "content", "data", "verdict",
  "feedback", "input", "output", "size", "object",
];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function valueText(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value, null, 2) ?? String(value);
}

/**
 * Versions of one record compared field by field, the first version present
 * the reference the others are marked against: the fields that differ, and
 * those that agree. Files compare by their text where every version's bytes
 * are text the inspection read, and otherwise by size and object hash.
 *
 * `decided` names the fields a choice decides: the differing fields among
 * them lead, and the others are set apart as `undecided`. A file's content is
 * what decides it: its text where the versions compare by text, else its size
 * and object hash. With no `decided`, or where no field it names differs,
 * every differing field leads.
 */
export function compareRecords(
  versions: ReadonlyArray<unknown>,
  decided?: readonly string[]
): RecordComparison {
  const records = versions.map((version) => (isRecord(version) ? { ...version } : null));
  const present = records.filter((record): record is Record<string, unknown> => record !== null);
  const files = present.some((record) => "size" in record && ("object" in record || "anchor" in record));
  let deciding = decided ? new Set(decided) : null;
  if (files) {
    const textual = present.every((record) => record.encoding === "utf-8" && typeof record.data === "string");
    for (const record of present) {
      delete record.encoding;
      if (!textual) {
        delete record.data;
      }
    }
    if (deciding) {
      deciding = new Set(textual ? ["data"] : ["size", "object"]);
    }
  }
  const names = new Set(present.flatMap((record) => Object.keys(record)));
  const ordered = [
    ...FIRST_FIELDS.filter((name) => names.has(name)),
    ...[...names].filter((name) => !FIRST_FIELDS.includes(name)).sort(),
  ];
  const reference = records.findIndex((record) => record !== null);
  const result: RecordComparison = { differing: [], undecided: [], agreeing: [] };
  for (const field of ordered) {
    const values = records.map((record) => ({
      present: !!record && field in record && record[field] !== undefined,
      text: record && field in record ? valueText(record[field]) : "",
    }));
    const shown = values.filter((_, index) => records[index] !== null);
    const same = shown.every((value) => value.present === shown[0].present && value.text === shown[0].text);
    if (same) {
      result.agreeing.push({ field, same, values });
      continue;
    }
    const base = values[reference].text;
    const firstOther = records.findIndex((record, index) => record !== null && index !== reference);
    let lineEndings = false;
    const marked = values.map((value, index) => {
      if (records[index] === null) {
        return value;
      }
      if (index === reference) {
        return firstOther < 0 ? value : { ...value, lines: compareText(base, values[firstOther].text).left };
      }
      const compared = compareText(base, value.text);
      lineEndings = lineEndings || compared.lineEndings;
      return { ...value, lines: compared.right };
    });
    result.differing.push({ field, same, values: marked, ...(lineEndings ? { lineEndings } : {}) });
  }
  if (deciding && result.differing.some((field) => deciding!.has(field.field))) {
    result.undecided = result.differing.filter((field) => !deciding!.has(field.field));
    result.differing = result.differing.filter((field) => deciding!.has(field.field));
  }
  return result;
}
