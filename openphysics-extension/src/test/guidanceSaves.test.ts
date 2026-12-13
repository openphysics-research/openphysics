import { strict as assert } from "node:assert";
import { test } from "node:test";

import { GUIDANCE_SAVE_TEXT, GuidanceNotSaved, GuidanceSaves } from "../guidanceSaves";
import type { ProjectGuidanceEntry, ProjectGuidanceResponse, ProjectGuidanceSave } from "../types";

function entry(id: string, content = `${id} content`): ProjectGuidanceEntry {
  return { id, title: null, content, enabled: true, tags: [] };
}

function list(entries: ProjectGuidanceEntry[], named = true): ProjectGuidanceResponse {
  return { guidance_id: "guidance", rendered_path: "", entries, ...(named ? { named_saves: true } : {}) };
}

/** A client that has read `entries` from an engine with the marker. */
function holding(...entries: ProjectGuidanceEntry[]): GuidanceSaves {
  const saves = new GuidanceSaves();
  saves.takeRead(saves.beginRead(), list(entries));
  return saves;
}

/** A post the test answers or fails. */
function held() {
  let settle!: { resolve(answer: ProjectGuidanceResponse): void; reject(error: Error): void };
  const post = (_body: ProjectGuidanceSave) =>
    new Promise<ProjectGuidanceResponse>((resolve, reject) => {
      settle = { resolve, reject };
    });
  return { post, answer: (answer: ProjectGuidanceResponse) => settle.resolve(answer), fail: (message: string) => settle.reject(new Error(message)) };
}

async function turn(): Promise<void> {
  for (let i = 0; i < 5; i += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

test("a listed entry's edit names that field alone; a new entry goes whole, and with the order where it does not stand last", () => {
  const saves = holding(entry("a"), entry("b"));
  assert.deepEqual(saves.edit("a", "title", "T"), { entries: [{ id: "a", title: "T" }] });
  const id = saves.add();
  assert.equal(saves.edit(id, "content", " 　\t"), null, "white space is no content");
  saves.move(id, -1);
  assert.deepEqual(saves.edit(id, "content", "New."), {
    entries: [{ id, title: "", content: "New.", enabled: true }],
    order: ["a", id, "b"],
  });
});

test("a delete of an entry never saved asks for nothing; of a listed one, names it", () => {
  const saves = holding(entry("a"));
  const id = saves.add();
  assert.equal(saves.remove(id), null);
  assert.deepEqual(saves.entries.map((e) => e.id), ["a"]);
  assert.deepEqual(saves.remove("a"), { delete: ["a"] });
});

test("an edit of an entry the list no longer holds throws the sentence", () => {
  const saves = holding(entry("a"));
  assert.throws(() => saves.edit("gone", "content", "typed"), { message: GUIDANCE_SAVE_TEXT.notHeld });
});

test("a save is asked only against a list that came with the marker", () => {
  const fresh = new GuidanceSaves();
  fresh.entries = [entry("a")];
  assert.throws(() => fresh.setEnabled("a", false), (error: unknown) => error instanceof GuidanceNotSaved && error.message === GUIDANCE_SAVE_TEXT.noList);
  const older = new GuidanceSaves();
  older.takeRead(older.beginRead(), list([entry("a")], false));
  assert.throws(() => older.setEnabled("a", false), { message: GUIDANCE_SAVE_TEXT.olderEngine });
});

test("emptying the content is refused for a listed entry and one whose first save is out, not for one never sent or refused", async () => {
  const saves = holding(entry("a"));
  assert.equal(saves.emptiesStoredContent("a", "content", " "), true);
  assert.equal(saves.emptiesStoredContent("a", "title", ""), false);
  const id = saves.add();
  assert.equal(saves.emptiesStoredContent(id, "content", ""), false);
  const engine = held();
  const sent = saves.send(saves.edit(id, "content", "New.")!, engine.post);
  await turn();
  assert.equal(saves.emptiesStoredContent(id, "content", ""), true, "its first save is out");
  engine.fail("disk full");
  await assert.rejects(sent);
  assert.equal(saves.emptiesStoredContent(id, "content", ""), false, "its first save was refused");
});

test("a refused field keeps its text over the engine's until the engine holds that text, as it trims it", () => {
  const saves = holding(entry("a", "stored"));
  saves.refuseField("a", "content", " typed　", "disk full");
  saves.takeRead(saves.beginRead(), list([entry("a", "stored")]));
  assert.equal(saves.entries[0].content, " typed　");
  assert.deepEqual(saves.fieldErrors(), [{ fieldId: "guidance:a:content", message: "disk full" }]);
  saves.takeRead(saves.beginRead(), list([entry("a", "typed")]));
  assert.equal(saves.entries[0].content, "typed");
  assert.deepEqual(saves.fieldErrors(), []);
});

test("a refused field of an entry the engine has never held keeps its error", () => {
  const saves = holding(entry("a"));
  const id = saves.add();
  saves.refuseField(id, "content", "New.", "disk full");
  saves.takeRead(saves.beginRead(), list([entry("a")]));
  assert.deepEqual(saves.entries.map((e) => [e.id, e.content]), [["a", "a content"], [id, "New."]]);
  assert.deepEqual(saves.fieldErrors(), [{ fieldId: `guidance:${id}:content`, message: "disk full" }]);
});

test("a save's answer is a read: it gives the marker, and a read begun before it changes nothing", async () => {
  const saves = holding(entry("a"));
  const before = saves.beginRead();
  await saves.send(saves.setEnabled("a", false)!, async () => list([{ ...entry("a"), enabled: false }], false));
  assert.equal(saves.takeRead(before, list([entry("a")])), false);
  assert.equal(saves.entries[0].enabled, false);
  assert.throws(() => saves.setEnabled("a", true), { message: GUIDANCE_SAVE_TEXT.olderEngine });
});

test("a refusal of an earlier edit is passed over where the field was edited since", () => {
  const saves = holding(entry("a", "stored"));
  saves.edit("a", "content", "A");
  const first = saves.askOf("a", "content");
  saves.edit("a", "content", "B");
  saves.refuseField("a", "content", "A", "disk full", first);
  assert.equal(saves.entries[0].content, "B");
  assert.deepEqual(saves.fieldErrors(), []);
  saves.refuseField("a", "content", "B", "disk full", saves.askOf("a", "content"));
  assert.deepEqual(saves.fieldErrors(), [{ fieldId: "guidance:a:content", message: "disk full" }]);
});

// A guard: it passes on the tree before, and holds the rule against a mutant of it.
test("a field's refusal is forgotten at its next edit", () => {
  const saves = holding(entry("a"));
  saves.refuseField("a", "content", "typed", "disk full");
  saves.edit("a", "content", "typed again");
  assert.deepEqual(saves.fieldErrors(), []);
});

// A guard: it passes on the tree before, and holds the rule against a mutant of it.
test("an answer with a save queued behind it lists the entries it served", async () => {
  const saves = holding(entry("a"));
  const id = saves.add();
  const engine = held();
  const first = saves.send(saves.edit(id, "content", "New.")!, engine.post);
  const second = saves.send(saves.setEnabled("a", false)!, engine.post);
  await turn();
  engine.answer(list([entry("a"), entry(id, "New.")]));
  assert.equal(await first, null, "a save waits behind it");
  assert.deepEqual(saves.edit(id, "title", "T"), { entries: [{ id, title: "T" }] });
  await turn();
  engine.answer(list([{ ...entry("a"), enabled: false }, entry(id, "New.")]));
  await second;
});

// A guard: it passes on the tree before, and holds the rule against a mutant of it.
test("an entry no answer has listed, with no card before it, keeps its place before the one after it", () => {
  const saves = holding(entry("a"), entry("b"));
  const id = saves.add();
  saves.move(id, -1);
  saves.move(id, -1);
  saves.takeRead(saves.beginRead(), list([entry("a"), entry("b"), entry("c")]));
  assert.deepEqual(saves.entries.map((e) => e.id), [id, "a", "b", "c"]);
});

// A guard: it passes on the tree before, and holds the rule against a mutant of it.
test("each unanswered save that carries a new card counts, so one that fails leaves the next's", async () => {
  const saves = holding(entry("a"));
  const id = saves.add();
  const engine = held();
  const first = saves.send(saves.edit(id, "content", "New.")!, engine.post);
  const second = saves.send(saves.edit(id, "title", "T")!, engine.post);
  await turn();
  engine.fail("disk full");
  await assert.rejects(first);
  await turn();
  assert.equal(saves.emptiesStoredContent(id, "content", ""), true, "the second save still carries it");
  engine.answer(list([entry("a"), { ...entry(id, "New."), title: "T" }]));
  await second;
});

// A guard: it passes on the tree before, and holds the rule against a mutant of it.
test("content is judged by the engine's trim, not JavaScript's", () => {
  const saves = holding(entry("a"));
  // U+001C is white space to the engine and not to JavaScript; U+FEFF the other way about.
  assert.equal(saves.emptiesStoredContent("a", "content", "\u001c"), true);
  assert.equal(saves.emptiesStoredContent("a", "content", "﻿"), false);
  const id = saves.add();
  assert.equal(saves.edit(id, "content", "\u001c"), null, "no content to the engine: held");
  assert.ok(saves.edit(id, "content", "﻿"), "content to the engine: saved");
});
