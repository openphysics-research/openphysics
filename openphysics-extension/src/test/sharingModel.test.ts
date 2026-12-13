import test from "node:test";
import assert from "node:assert/strict";
import {
  acceptsAnswer,
  arrangeChoices,
  changedAfterPush,
  checkpointLabels,
  checkpointName,
  compareRecords,
  compareText,
  diffSequence,
  createdWithText,
  createdWithTexts,
  detachConfirmationMessage,
  fillText,
  noteChanges,
  noteMarks,
  openChoiceIds,
  operationName,
  ownProgress,
  progressLine,
  pushConfirmationMessage,
  pushNoteFields,
  pushPreviewSummary,
  reconcileAnswers,
  SHARING_TEXT,
  shortCheckpointId,
  TRUST_POLICIES,
  trustRequest,
} from "../sharingModel";
import type { SharingCheckpointNote, SharingChoice, SharingManifest } from "../types";

function choice(over: Partial<SharingChoice>): SharingChoice {
  return {
    choice_id: "unit:node:node-aa11",
    kind: "alternatives",
    unit: { family: "node", id: "node-aa11" },
    options: ["workspace", "origin-1:abc", "keep_both"],
    selected: null,
    sources: ["origin-1:abc"],
    contribution: null,
    fields: [],
    related: null,
    ...over,
  };
}

test("a checkpoint id is shown by its first twelve characters", () => {
  assert.equal(shortCheckpointId("0123456789abcdef".repeat(4)), "0123456789ab");
  assert.equal(shortCheckpointId(null), "");
});

test("a refreshed preview keeps exactly the answers its refresh kept", () => {
  const answers = {
    "unit:node:node-aa11": "keep_both", // kept: the refresh carries it as selected
    "label:node:node-cc33": "C_ours", // dropped: its inputs moved, the default is back
    "removal:node:node-gone": "deleted", // its choice is gone from the refresh
  };
  const kept = reconcileAnswers(answers, {
    choices: [
      choice({ choice_id: "unit:node:node-aa11", selected: "keep_both" }),
      choice({ choice_id: "label:node:node-cc33", kind: "label", options: ["suffix"], selected: "suffix" }),
    ],
  });
  assert.deepEqual(kept, { "unit:node:node-aa11": "keep_both" });
});

test("a refresh that kept nothing leaves no answer", () => {
  assert.deepEqual(
    reconcileAnswers({ "unit:node:node-aa11": "keep_both" }, { choices: [choice({ selected: null })] }),
    {}
  );
});

test("the open choices are the unresolved ones still unanswered", () => {
  const preview = { unresolved: ["a", "b", "c"] };
  assert.deepEqual(openChoiceIds(preview, {}), ["a", "b", "c"]);
  assert.deepEqual(openChoiceIds(preview, { b: "workspace", c: "  " }), ["a", "c"]);
});

test("an answer is accepted from the choice's options, and a label choice takes any label", () => {
  const alternatives = choice({});
  assert.equal(acceptsAnswer(alternatives, "keep_both"), true);
  assert.equal(acceptsAnswer(alternatives, "somebody_else"), false);
  const label = choice({ kind: "label", options: ["suffix"] });
  assert.equal(acceptsAnswer(label, "suffix"), true);
  assert.equal(acceptsAnswer(label, "C_ours"), true);
  assert.equal(acceptsAnswer(label, "   "), false);
});

test("the Push preview summary counts what the database holds and names its parents", () => {
  const manifest: SharingManifest = {
    format_version: 1,
    origin: "origin-1",
    collaborator_name: "Ada",
    created_at: "2026-09-27T11:00:00Z",
    scope: [],
    created_with: { backend: "0.1.16", frontend: null },
    database: { hash: "d".repeat(64), size: 4096, raw_size: 65536, schema_version: 4 },
    settings: {},
    provenance: [
      { source: "p-base", kind: "full", scope: [], units: [], order: 0 },
      { source: "p-q", kind: "full", scope: [], units: [{ family: "goal", id: "g1", disposition: "rejected" }], order: 1 },
      { source: "p-old", kind: "units", scope: [], units: [{ family: "goal", id: "g2", disposition: "retained" }], order: 2 },
    ],
  };
  assert.deepEqual(pushPreviewSummary({ manifest, counts: { units: 3, files: 1, directories: 2 } }), {
    parents: ["p-base", "p-q"],
    contributions: [{ source: "p-old", units: 1 }],
    units: 3,
    files: 1,
    directories: 2,
  });
});

test("the versions a checkpoint was made with name the frontend only where one spawned the daemon", () => {
  assert.equal(
    createdWithText({ backend: "0.1.16", frontend: "0.1.17" }),
    "pushed with engine 0.1.16, extension 0.1.17"
  );
  assert.equal(createdWithText({ backend: "0.1.16", frontend: null }), "pushed with engine 0.1.16");
  assert.equal(createdWithText(null), null);
  assert.deepEqual(
    createdWithTexts([
      { checkpoint_id: "a", created_with: { backend: "1", frontend: "2" } },
      { checkpoint_id: "b", created_with: null },
    ]),
    { a: "pushed with engine 1, extension 2", b: null }
  );
});

test("the confirmations name the origin and the checkpoint", () => {
  assert.equal(
    detachConfirmationMessage({ label: "Group", origin_id: "origin-1" }),
    'Detach origin "Group"?'
  );
  assert.equal(
    pushConfirmationMessage({ label: "Group", origin_id: "origin-1" }, { checkpoint_id: "f".repeat(64), origin_id: "origin-1" }),
    'Push checkpoint ffffffffffff to "Group"?'
  );
  assert.equal(
    pushConfirmationMessage(undefined, { checkpoint_id: "f".repeat(64), origin_id: "origin-1" }),
    'Push checkpoint ffffffffffff to "origin-1"?'
  );
});

test("a template fills its named values and leaves an unknown marker as it stands", () => {
  assert.equal(fillText("{operation} of {checkpoint}", { operation: "Pull", checkpoint: "abc" }), "Pull of abc");
  assert.equal(fillText("{a} and {b}", { a: 1 }), "1 and {b}");
});

test("the operations carry the contract's names", () => {
  assert.equal(operationName("pull"), "Pull");
  assert.equal(operationName("move_base"), "Move Base");
  for (const term of ["Push", "Pull", "Move Base", "Diff", "Revisit"]) {
    assert.ok(
      Object.values(SHARING_TEXT).some((value) =>
        typeof value === "string" ? value.includes(term) : Object.values(value).includes(term)
      ),
      `the panel's text uses the operation name ${term}`
    );
  }
});

test("a policy request names the policy, and the preferred side only under prefer_source", () => {
  assert.deepEqual(TRUST_POLICIES, ["higher", "lower", "prefer_source", "individual"]);
  assert.deepEqual(trustRequest("lower", "origin-1:abc"), { policy: "lower" });
  assert.deepEqual(trustRequest("prefer_source", " origin-1:abc "), {
    policy: "prefer_source",
    prefer_source: "origin-1:abc",
  });
  assert.equal(trustRequest("prefer_source", ""), undefined, "prefer_source needs its side");
  assert.equal(trustRequest("strongest", undefined), undefined);
});

test("each policy carries design section 7's name", () => {
  assert.deepEqual(
    TRUST_POLICIES.map((policy) => SHARING_TEXT.policies[policy]),
    ["Higher trust", "Lower trust", "Prefer a source", "Review individually"]
  );
});

test("a snapshot is the panel's own only where it is active and carries the request's id", () => {
  const own = { active: true, operation: "push" as const, stage: "verifying" as const, client_request_id: "r1" };
  assert.equal(ownProgress(own, "r1"), own);
  assert.equal(ownProgress({ ...own, client_request_id: "r2" }, "r1"), null);
  assert.equal(ownProgress({ active: true, operation: "push", stage: "verifying" }, "r1"), null);
  assert.equal(ownProgress({ active: false, client_request_id: "r1" }, "r1"), null);
  assert.equal(ownProgress({ active: true, client_request_id: "r1" }, "r1"), null);
  assert.equal(ownProgress(null, "r1"), null);
});

test("the working line names the stage, what it names, and its counter", () => {
  assert.equal(
    progressLine({ stage: "writing_objects", done: 2048, total: 34251 }),
    fillText(SHARING_TEXT.progressCount, {
      stage: SHARING_TEXT.stages.writing_objects,
      done: 2048,
      total: 34251,
    })
  );
  assert.equal(progressLine({ stage: "committing" }), SHARING_TEXT.stages.committing);
  // A checkpoint by its first 12 characters.
  assert.match(progressLine({ stage: "materializing", detail: "a".repeat(64), done: 0, total: 1 }), /aaaaaaaaaaaa \(0\/1\)$/);
  assert.doesNotMatch(progressLine({ stage: "materializing", detail: "a".repeat(64) }), /a{13}/);
  // A stage this build has no text for is shown by its name.
  assert.equal(progressLine({ stage: "reindexing" as never }), "reindexing");
});

test("every stage the contract names has its text", () => {
  assert.deepEqual(Object.keys(SHARING_TEXT.stages).sort(), [
    "building",
    "capturing",
    "committing",
    "comparing",
    "confirming",
    "finishing",
    "materializing",
    "planning",
    "recording",
    "staging",
    "verifying",
    "writing_checkpoint",
    "writing_objects",
  ]);
});

// ---- checkpoint notes ----------------------------------------------------------

const NOTE: SharingCheckpointNote = {
  label: "Two-loop check",
  label_changed_at: "2026-09-27T10:30:00Z",
  label_changed_by: "Ada",
  message: "",
  message_changed_at: "2026-09-28T08:00:00Z",
  message_changed_by: "Grace",
};

test("a note field is marked changed after the Push only where its time is later than the manifest's", () => {
  const row = { checkpoint_id: "a".repeat(64), created_at: "2026-09-27T10:30:00Z", note: NOTE };
  assert.equal(changedAfterPush(row, "label"), null, "set at the Push's own time");
  assert.equal(changedAfterPush(row, "message"), "Grace", "cleared since, by Grace");
  assert.equal(changedAfterPush({ ...row, created_at: "2026-09-29T00:00:00Z" }, "message"), null);
  assert.equal(changedAfterPush({ ...row, created_at: null }, "message"), null, "no Push time to compare with");
  const unset = { ...NOTE, message_changed_at: null, message_changed_by: null };
  assert.equal(changedAfterPush({ ...row, note: unset }, "message"), null, "never set");
  assert.deepEqual(noteMarks([row]), { ["a".repeat(64)]: { label: null, message: "Grace" } });
});

test("a note edit sends only the fields that differ from what the editor opened on, stripped", () => {
  const opened = { label: "Two-loop check", message: "Agrees." };
  assert.deepEqual(noteChanges(opened, { label: " Two-loop check ", message: "Agrees." }), {});
  assert.deepEqual(noteChanges(opened, { label: "Two-loop check", message: " Revised.\n" }), { message: "Revised." });
  assert.deepEqual(noteChanges(opened, { label: "  ", message: "Agrees." }), { label: "" }, "an emptied field clears");
  assert.deepEqual(noteChanges(opened, { label: "New", message: "" }), { label: "New", message: "" });
});

test("a note field is compared with what its field showed: stripped, a label without line breaks, a message with LF", () => {
  // Stored outside the panel: surrounding spaces, a line break in the label,
  // CRLF and CR in the message. Each is untouched as its field shows it.
  const opened = { label: " Two-loop\r\ncheck ", message: "Agrees\r\nwith\rit.  " };
  assert.deepEqual(noteChanges(opened, { label: "Two-loopcheck", message: "Agrees\nwith\nit." }), {});
  assert.deepEqual(noteChanges(opened, { label: " Two-loopcheck", message: "Agrees\nwith\nit.  " }), {});
  assert.deepEqual(noteChanges(opened, { label: "Two-loop check", message: "Agrees\nwith\nit." }), {
    label: "Two-loop check",
  });
  assert.deepEqual(noteChanges(opened, { label: "Two-loopcheck", message: "Agrees\nwith it." }), {
    message: "Agrees\nwith it.",
  });
});

test("a Push preview carries each label or message typed, stripped, and none left empty", () => {
  assert.deepEqual(pushNoteFields(" Two-loop ", "Agrees.\n"), { label: "Two-loop", message: "Agrees." });
  assert.deepEqual(pushNoteFields("", "  "), {});
  assert.deepEqual(pushNoteFields(undefined, "M"), { message: "M" });
  assert.equal(SHARING_TEXT.editedAfterPush, "edited after the Push by {name}");
});

// ---- names, the choices' order, and comparisons ----------------------------------

test("a checkpoint is named by its note's label beside its first characters, those alone without one", () => {
  const id = "c".repeat(64);
  assert.equal(checkpointName(id, "Ricci contraction"), "Ricci contraction (cccccccccccc)");
  assert.equal(checkpointName(id, "  "), "cccccccccccc");
  assert.equal(checkpointName(id), "cccccccccccc");
  assert.deepEqual(
    checkpointLabels([
      { checkpoint_id: "a", note: { label: "Two-loop", label_changed_at: null, label_changed_by: null, message: "", message_changed_at: null, message_changed_by: null } },
      { checkpoint_id: "b", note: { label: "", label_changed_at: null, label_changed_by: null, message: "", message_changed_at: null, message_changed_by: null } },
    ]),
    { a: "Two-loop" }
  );
  assert.equal(
    pushConfirmationMessage({ label: "Group", origin_id: "origin-1" }, { checkpoint_id: "f".repeat(64), origin_id: "origin-1" }, "Merged"),
    'Push checkpoint Merged (ffffffffffff) to "Group"?'
  );
});

test("a preview first shown lists its unresolved choices first; afterwards each keeps its place", () => {
  const preview = (ids: string[], unresolved: string[] = []) => ({
    choices: ids.map((choice_id) => choice({ choice_id, unit: { family: "node", id: `node-${choice_id}` } })),
    unresolved,
  });
  const first = arrangeChoices([], preview(["a", "b", "c", "d"], ["c", "a"]), null);
  assert.deepEqual(first, ["a", "c", "b", "d"]);
  // An answer resolves `c`: the daemon's order is its own, the shown one stays.
  assert.deepEqual(arrangeChoices(first, preview(["d", "c", "b", "a"]), "c"), ["a", "c", "b", "d"]);
  // A choice the answer raised goes directly beneath the answered one.
  assert.deepEqual(arrangeChoices(first, preview(["raised", "a", "b", "c", "d"]), "c"), ["a", "c", "raised", "b", "d"]);
  // One no longer offered leaves its place; with no answered choice, a raised
  // one goes last.
  assert.deepEqual(arrangeChoices(first, preview(["a", "b", "d", "new"]), null), ["a", "b", "d", "new"]);
  // One that leaves above the answered choice, or the answered choice itself,
  // keeps its place; one below it leaves.
  assert.deepEqual(arrangeChoices(first, preview(["a", "d"]), "b"), ["a", "c", "b", "d"]);
  assert.deepEqual(arrangeChoices(first, preview(["a", "b"]), "c"), ["a", "c", "b"]);
  // One kept so stays kept through the resolutions that follow.
  assert.deepEqual(arrangeChoices(["a", "c", "b"], preview(["a", "b"]), "a", new Set(["c"])), ["a", "c", "b"]);
});

test("a raised choice goes beneath the choice naming its unit, the choice answered last where none does", () => {
  // Two answers out in one resolution: keep_both on X, then a removal of E.
  // The copy's label goes beneath X's choice, which keeps the copy; a support
  // choice beneath the choice of the unit it names; the rest beneath E's.
  const shown = ["unit:node:x", "removal:node:e", "unit:node:s"];
  const copy = { family: "node", id: "node-copy" };
  const choices = [
    choice({ choice_id: "label:node:x@side", kind: "label", unit: copy }),
    choice({ choice_id: "support:node:t", kind: "support", unit: { family: "node", id: "node-t" }, related: { family: "node", id: "node-s" } }),
    choice({ choice_id: "unit:node:x", unit: { family: "node", id: "node-x" }, copies: [copy] }),
    choice({ choice_id: "removal:node:e", kind: "removal", unit: { family: "node", id: "node-e" } }),
    choice({ choice_id: "label:node:c", kind: "label", unit: { family: "node", id: "node-c" } }),
    choice({ choice_id: "unit:node:s", unit: { family: "node", id: "node-s" } }),
    choice({ choice_id: "label:node:d", kind: "label", unit: { family: "node", id: "node-d" } }),
  ];
  assert.deepEqual(arrangeChoices(shown, { choices, unresolved: [] }, "removal:node:e"), [
    "unit:node:x", "label:node:x@side",
    "removal:node:e", "label:node:c", "label:node:d",
    "unit:node:s", "support:node:t",
  ]);
});

test("the edit between two sequences is the shortest, its equal runs a longest common subsequence", () => {
  let seed = 11;
  const next = () => (seed = (seed * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff;
  const common = (a: string[], b: string[]): number => {
    const table = Array.from({ length: a.length + 1 }, () => new Array<number>(b.length + 1).fill(0));
    for (let i = a.length - 1; i >= 0; i -= 1) {
      for (let j = b.length - 1; j >= 0; j -= 1) {
        table[i][j] = a[i] === b[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
      }
    }
    return table[0][0];
  };
  for (let trial = 0; trial < 500; trial += 1) {
    const a = Array.from({ length: Math.floor(next() * 10) }, () => "abc"[Math.floor(next() * 3)]);
    const b = Array.from({ length: Math.floor(next() * 10) }, () => "abc"[Math.floor(next() * 3)]);
    const runs = diffSequence(a, b);
    const left = runs.filter((run) => run.kind !== "insert").flatMap((run) => run.items);
    const right = runs.filter((run) => run.kind !== "delete").flatMap((run) => run.items);
    assert.deepEqual([left, right], [a, b]);
    assert.equal(runs.filter((run) => run.kind === "equal").reduce((sum, run) => sum + run.items.length, 0), common(a, b));
  }
});

test("two versions of a text are marked by line, and by word within a changed line", () => {
  const compared = compareText("same\ndθ/dλ = −θ²/2 − R_ab k^a k^b\nold line", "same\ndθ/dλ = −θ²/2 − 8πG T_ab k^a k^b");
  assert.deepEqual(compared.left[0], { segments: [{ text: "same" }] });
  assert.equal(compared.left[1].mark, "removed");
  assert.deepEqual(compared.left[1].segments.filter((part) => part.mark).map((part) => part.text), ["R_ab"]);
  assert.equal(compared.right[1].mark, "added");
  assert.deepEqual(compared.right[1].segments.filter((part) => part.mark).map((part) => part.text), ["8πG T_ab"]);
  assert.deepEqual(compared.left[2], { mark: "removed", segments: [{ text: "old line", mark: "removed" }] });
  assert.equal(compared.right.length, 2);
});

test("records compare field by field; a text file by its text, any other file by size and hash", () => {
  const records = compareRecords([
    { label: "X", content: "a b c", created_at: "t" },
    { label: "X", content: "a x c", created_at: "t" },
  ]);
  assert.deepEqual(records.differing.map((field) => field.field), ["content"]);
  assert.deepEqual(records.agreeing.map((field) => field.field), ["label", "created_at"]);
  const file = (data: string, encoding: string, object: string) => ({ anchor: { kind: "project" }, path: "f.tex", object, size: data.length, encoding, data });
  const text = compareRecords([file("one\nours\n", "utf-8", "a".repeat(64)), file("one\ntheirs\n", "utf-8", "b".repeat(64))]);
  assert.deepEqual(text.differing.map((field) => field.field), ["data", "size", "object"]);
  const binary = compareRecords([file("AAAA", "base64", "a".repeat(64)), file("one\n", "utf-8", "b".repeat(64))]);
  assert.deepEqual(binary.differing.map((field) => field.field), ["object"]);
  assert.ok(!binary.differing.concat(binary.agreeing).some((field) => field.field === "data"));
  const absent = compareRecords([{ label: "X" }, null, { label: "Y" }]);
  assert.deepEqual(absent.differing[0].values.map((value) => value.present), [true, false, true]);
});

test("two texts that differ only in how they end their lines mark no line, and say so", () => {
  const compared = compareText("a\r\nb\r\n", "a\nb\n");
  assert.equal(compared.lineEndings, true);
  assert.ok([...compared.left, ...compared.right].every((line) => !line.mark && line.segments.every((part) => !part.mark)));
  const [field] = compareRecords([{ data: "a\r\nb\r\n" }, { data: "a\nb\n" }]).differing;
  assert.equal(field.lineEndings, true);
  assert.equal(compareText("a\nb", "a\nc").lineEndings, false);
});

test("a shared line that ends one way in one version and the other way in the other is said, wherever it stands", () => {
  assert.equal(compareText("a\r\nb\n", "a\r\nb\r\n").lineEndings, true);
  assert.equal(compareText("a\r\nb\r\n", "a\r\nb\r\n").lineEndings, false);
  assert.equal(compareText("a\nb", "a\nb\n").lineEndings, false, "a last line without an ending is no line-ending difference");
  assert.equal(compareText("x\r\na\n", "y\na\n").lineEndings, false, "a changed line's ending is part of its change");
});
