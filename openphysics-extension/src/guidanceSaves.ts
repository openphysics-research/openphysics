/** The saves of the Project Guidance panel and the wizard's guidance step.
 *
 * `POST /project-guidance` accepts changes to named fields, deletions and moves.
 * A client keeps the list it shows, the ids an answer of the
 * engine has listed, and whether the last answer carried `named_saves`; it
 * builds each body from the action the person took, and sends the saves one
 * behind the other.
 *
 * An entry no answer has listed is new to the engine: it goes whole with every
 * save until an answer lists it, and with `order` where its card does not
 * stand last. A client saves only against a list that came with the marker,
 * and asks again when the queue sends. A field whose save was refused keeps
 * what was typed, and its error, when the list is read again, unless the field
 * was asked again since. */

import { engineTrim } from "./guidanceAudience";
import type {
  ProjectGuidanceEntry,
  ProjectGuidanceResponse,
  ProjectGuidanceSave,
  ProjectGuidanceSaveEntry,
} from "./types";

/** What the two editors say when they save nothing. */
export const GUIDANCE_SAVE_TEXT = {
  // In the Project Guidance panel and the wizard's guidance step, where the list they hold came from an engine that does not take this save
  olderEngine: "This engine is older than the extension and cannot take this save. Update the engine, then try again.",
  // In the Project Guidance panel and the wizard's guidance step, where they hold no list because the read failed
  noList: "The entries could not be read, so nothing was saved. Try again.",
  // In the Content field of a stored entry that is emptied, in the Project Guidance panel and the wizard's guidance step
  emptiedContent: "An entry needs content, so the stored text was kept. Delete the entry to remove it.",
  // The error message of the Project Guidance panel and of the wizard's guidance step, by itself, where the entry edited is no longer in the list they hold (another writer deleted it)
  notHeld: "This entry is no longer in the list, so the change was not saved.",
};

/** What the two editors put before a failed or refused save's own message. */
// The Project Guidance panel's words, now also the wizard's guidance step's, before a failed or refused save's message
export const GUIDANCE_ACTION_FAILED = "OpenPhysics Project Guidance action failed: ";

/** A save the client did not send: the list it holds did not come with
 *  `named_saves`. Its message is the sentence the person is shown. */
export class GuidanceNotSaved extends Error {
  constructor(message: string) {
    super(message);
    this.name = "GuidanceNotSaved";
  }
}

/** An edit of an entry the list no longer holds. Its message is the sentence
 *  the person is shown, as the editor's error message: the entry's card has
 *  left the page. */
export class GuidanceEntryNotHeld extends Error {
  constructor() {
    super(GUIDANCE_SAVE_TEXT.notHeld);
    this.name = "GuidanceEntryNotHeld";
  }
}

/** A field whose save was refused, by its smart-field id. */
export interface GuidanceFieldError {
  fieldId: string;
  message: string;
}

/** A guidance entry's smart-field id. */
export function guidanceFieldId(id: string, field: string): string {
  return `guidance:${id}:${field}`;
}

interface RefusedField {
  id: string;
  field: string;
  value: string;
  message: string;
}

/** What an action changes: an entry's fields, a delete, or the order. */
interface Change {
  entry?: ProjectGuidanceSaveEntry;
  delete?: string[];
  order?: boolean;
}

function hasContent(entry: ProjectGuidanceEntry): boolean {
  return engineTrim(String(entry.content ?? "")) !== "";
}

export class GuidanceSaves {
  /** The list the client shows: the engine's last list applied, with the
   *  entries no answer has listed where their cards stand. */
  entries: ProjectGuidanceEntry[] = [];
  private readonly listed = new Set<string>();
  /** The ids of entries no answer has listed that a save has carried. */
  private readonly carried = new Set<string>();
  /** For each entry no answer has listed, the saves asked and not yet
   *  answered that carry it whole. */
  private readonly sending = new Map<string, number>();
  /** Whether the latest answer carried `named_saves`; undefined while no
   *  answer has come. */
  private named: boolean | undefined;
  private markerRead = 0;
  /** The number of the last read begun, and of the latest one applied: an
   *  answer is applied unless a read begun after it has already been. A
   *  save's answer is a read, numbered when it arrives. */
  private readsBegun = 0;
  private readApplied = 0;
  private queue: Promise<unknown> = Promise.resolve();
  private savesUnanswered = 0;
  private readonly refused = new Map<string, RefusedField>();
  /** For each field, by its smart-field id, the number of its latest edit. */
  private readonly asks = new Map<string, number>();

  /** `audienceOf` gives the audience a new entry is saved with. */
  constructor(private readonly audienceOf: (id: string) => readonly string[] | undefined = () => undefined) {}

  /** Whether an answer has listed the entry. */
  isListed(id: string): boolean {
    return this.listed.has(id);
  }

  /** The fields whose save was refused, each with its error. */
  fieldErrors(): GuidanceFieldError[] {
    return [...this.refused.entries()].map(([fieldId, refused]) => ({ fieldId, message: refused.message }));
  }

  /** Number a read as it begins. */
  beginRead(): number {
    this.readsBegun += 1;
    return this.readsBegun;
  }

  /** Take a read's answer: its marker, and its list unless a save is
   *  unanswered (that save's answer is the list) or a read begun after it has
   *  been applied. Returns whether the list was applied. */
  takeRead(read: number, answer: ProjectGuidanceResponse): boolean {
    this.takeMarker(read, answer);
    if (this.savesUnanswered > 0 || read <= this.readApplied) {
      return false;
    }
    this.readApplied = read;
    this.merge(answer.entries ?? []);
    return true;
  }

  /** Add a blank entry, held here until it has content; returns its id. */
  add(): string {
    let id = `guidance-${Date.now()}`;
    while (this.entries.some((entry) => entry.id === id)) {
      id = `${id}-1`;
    }
    this.entries = [...this.entries, { id, title: "", content: "", enabled: true }];
    return id;
  }

  /** Whether an edit empties the content of an entry the engine holds, or
   *  one whose first save is out. The editors send no such edit: the stored
   *  text is kept, and the field says why. */
  emptiesStoredContent(id: string, field: string, value: string): boolean {
    return field === "content" && (this.listed.has(id) || this.sending.has(id)) && engineTrim(value) === "";
  }

  /** An edit of one field, numbered as the field's latest (`askOf`). The
   *  field's earlier refusal is forgotten. An edit of an entry the list no
   *  longer holds throws `GuidanceEntryNotHeld`. */
  edit(id: string, field: string, value: string): ProjectGuidanceSave | null {
    this.forgetRefusal(id, field);
    const fieldId = guidanceFieldId(id, field);
    this.asks.set(fieldId, (this.asks.get(fieldId) ?? 0) + 1);
    if (!this.entries.some((entry) => entry.id === id)) {
      throw new GuidanceEntryNotHeld();
    }
    const next = this.entries.map((entry) => (entry.id === id ? { ...entry, [field]: value } : entry));
    return this.ask(next, { entry: { id, [field]: value } });
  }

  setEnabled(id: string, enabled: boolean): ProjectGuidanceSave | null {
    if (!this.entries.some((entry) => entry.id === id)) {
      return null;
    }
    const next = this.entries.map((entry) => (entry.id === id ? { ...entry, enabled } : entry));
    return this.ask(next, { entry: { id, enabled } });
  }

  setAudience(id: string, names: readonly string[]): ProjectGuidanceSave | null {
    if (!this.entries.some((entry) => entry.id === id)) {
      return null;
    }
    return this.ask(this.entries, { entry: { id, audience: [...names] } });
  }

  remove(id: string): ProjectGuidanceSave | null {
    if (!this.entries.some((entry) => entry.id === id)) {
      return null;
    }
    const next = this.entries.filter((entry) => entry.id !== id);
    const known = this.listed.has(id) || this.carried.has(id);
    const body = this.ask(next, known ? { delete: [id] } : {});
    for (const fieldId of [...this.refused.keys()]) {
      if (this.refused.get(fieldId)!.id === id) {
        this.refused.delete(fieldId);
      }
    }
    return body;
  }

  move(id: string, delta: number): ProjectGuidanceSave | null {
    const index = this.entries.findIndex((entry) => entry.id === id);
    const target = index + delta;
    if (index < 0 || target < 0 || target >= this.entries.length) {
      return null;
    }
    const next = [...this.entries];
    [next[index], next[target]] = [next[target], next[index]];
    return this.ask(next, { order: true });
  }

  /** Throw where a save may not be sent: the last answer did not carry
   *  `named_saves`, or no answer has come. */
  check(): void {
    if (this.named === true) {
      return;
    }
    throw new GuidanceNotSaved(this.named === false ? GUIDANCE_SAVE_TEXT.olderEngine : GUIDANCE_SAVE_TEXT.noList);
  }

  /** The number of the field's latest edit; 0 where it has none. */
  askOf(id: string, field: string): number {
    return this.asks.get(guidanceFieldId(id, field)) ?? 0;
  }

  /** Keep what was typed in a field whose save was refused, with its error,
   *  until the field is saved again. `ask` is the number of the edit whose
   *  save was refused: where the field has been asked again since, the
   *  refusal is passed over, the later text standing. */
  refuseField(id: string, field: string, value: string, message: string, ask?: number): void {
    if (ask !== undefined && ask !== this.askOf(id, field)) {
      return;
    }
    this.refused.set(guidanceFieldId(id, field), { id, field, value, message });
    this.entries = this.entries.map((entry) => (entry.id === id ? { ...entry, [field]: value } : entry));
  }

  forgetRefusal(id: string, field: string): void {
    this.refused.delete(guidanceFieldId(id, field));
  }

  /** Send a save behind every save asked before it, asking for the marker
   *  again when its turn comes. Its answer is applied where no save waits
   *  behind it; returns the answer where it was, and null where it was not. A
   *  save that fails or is refused throws, and is not sent again. */
  send(
    body: ProjectGuidanceSave,
    post: (body: ProjectGuidanceSave) => Promise<ProjectGuidanceResponse>,
  ): Promise<ProjectGuidanceResponse | null> {
    this.savesUnanswered += 1;
    const whole = (body.entries ?? []).map((entry) => entry.id).filter((id) => !this.listed.has(id));
    for (const id of whole) {
      this.sending.set(id, (this.sending.get(id) ?? 0) + 1);
    }
    const turn = this.queue.then(async () => {
      let answer: ProjectGuidanceResponse;
      try {
        this.check();
        answer = await post(body);
      } finally {
        this.savesUnanswered -= 1;
        for (const id of whole) {
          const left = (this.sending.get(id) ?? 1) - 1;
          if (left > 0) {
            this.sending.set(id, left);
          } else {
            this.sending.delete(id);
          }
        }
      }
      const read = this.beginRead();
      this.takeMarker(read, answer);
      const served = answer.entries ?? [];
      if (this.savesUnanswered > 0) {
        // A save waits behind this one: its answer is the list to take.
        this.readApplied = Math.max(this.readApplied, read);
        for (const entry of served) {
          this.listed.add(entry.id);
          this.carried.delete(entry.id);
        }
        return null;
      }
      this.readApplied = read;
      this.merge(served);
      return answer;
    });
    this.queue = turn.catch(() => undefined);
    return turn;
  }

  /** Take a read's marker where no later read's has been taken, whether or
   *  not its list is applied. */
  takeMarker(read: number, answer: ProjectGuidanceResponse): void {
    if (read > this.markerRead) {
      this.markerRead = read;
      this.named = answer.named_saves === true;
    }
  }

  /** The body an action asks for, the list as it leaves it being `next`; null
   *  where the action asks the engine for nothing. The list is taken only
   *  where the save may be sent. */
  private ask(next: ProjectGuidanceEntry[], change: Change): ProjectGuidanceSave | null {
    const target = change.entry?.id;
    const own = Boolean(
      change.delete?.length
      || change.order
      || (target !== undefined && (
        this.listed.has(target) || next.some((entry) => entry.id === target && hasContent(entry))
      )),
    );
    if (!own) {
      this.entries = next;
      return null;
    }
    this.check();
    const entries: ProjectGuidanceSaveEntry[] = [];
    if (change.entry && this.listed.has(change.entry.id)) {
      entries.push(change.entry);
    }
    const whole = next.filter((entry) => !this.listed.has(entry.id) && hasContent(entry));
    for (const entry of whole) {
      const audience = entry.id === target && change.entry?.audience ? change.entry.audience : this.audienceOf(entry.id);
      entries.push({
        id: entry.id,
        title: entry.title ?? null,
        content: String(entry.content ?? ""),
        enabled: Boolean(entry.enabled),
        ...(audience !== undefined ? { audience: [...audience] } : {}),
      });
      this.carried.add(entry.id);
    }
    const last = next.at(-1)?.id;
    const body: ProjectGuidanceSave = {};
    if (entries.length) {
      body.entries = entries;
    }
    if (change.delete?.length) {
      body.delete = change.delete;
    }
    if (change.order || whole.some((entry) => entry.id !== last)) {
      body.order = next.map((entry) => entry.id);
    }
    this.entries = next;
    return body;
  }

  /** Apply a list the engine answered: its entries in its order, with each
   *  entry no answer has listed where its card stood, and a refused field's
   *  typed text in place of the stored one. A refusal ends where the list
   *  holds the entry with the field's text, as the engine trims it. */
  private merge(served: ProjectGuidanceEntry[]): void {
    const ids = new Set(served.map((entry) => entry.id));
    const merged: ProjectGuidanceEntry[] = served.map((entry) => ({ ...entry, enabled: Boolean(entry.enabled) }));
    const placeOf = (id: string): number => merged.findIndex((held) => held.id === id);
    this.entries.forEach((entry, index) => {
      if (ids.has(entry.id) || this.listed.has(entry.id)) {
        return;
      }
      // After the card it stood behind, else before the one it stood ahead
      // of, else last.
      const before = this.entries.slice(0, index).reverse().map((held) => placeOf(held.id)).find((place) => place >= 0);
      const after = this.entries.slice(index + 1).map((held) => placeOf(held.id)).find((place) => place >= 0);
      merged.splice(before !== undefined ? before + 1 : after ?? merged.length, 0, entry);
    });
    for (const id of ids) {
      this.listed.add(id);
      this.carried.delete(id);
    }
    for (const [fieldId, refused] of [...this.refused]) {
      const index = merged.findIndex((entry) => entry.id === refused.id);
      const stored = served.find((entry) => entry.id === refused.id) as Record<string, unknown> | undefined;
      if (index < 0 || (stored && String(stored[refused.field] ?? "") === engineTrim(refused.value))) {
        this.refused.delete(fieldId);
        continue;
      }
      merged[index] = { ...merged[index], [refused.field]: refused.value };
    }
    this.entries = merged;
  }
}
