/** A double of the engine's project-guidance routes, shared by the Project
 *  Guidance panel's tests and the wizard's: `GET /project-guidance`, the save
 *  of `POST /project-guidance` under the engine's rules, and the role
 *  catalogue. */

import { strict as assert } from "node:assert";
import { engineTrim } from "../guidanceAudience";
import type { ProjectGuidanceSave, ProjectGuidanceSaveEntry } from "../types";

export interface Row {
  id: string;
  title: string | null;
  content: string;
  enabled: boolean;
  author_kind: string;
  tags: string[];
}

export const ROLES = [
  { role_id: "orchestrator", display_name: "Orchestrator", display_order: 1, must_be_main: true, can_orchestrate: true },
  { role_id: "assistant", display_name: "Assistant", display_order: 2, must_be_main: true, can_orchestrate: false },
  { role_id: "calculator", display_name: "Calculator", display_order: 10, must_be_main: false, can_orchestrate: false },
  { role_id: "writer", display_name: "Writer", display_order: 16, must_be_main: false, can_orchestrate: false },
  { role_id: "reviewer", display_name: "Reviewer", display_order: 19, must_be_main: false, can_orchestrate: false },
];

export type Kind = "read" | "save" | "roles";

/** One call to the engine, answered when the test says so where its kind is
 *  held, and at once otherwise. A read answers the rows as they stood when it
 *  was made; a save is applied when it is answered. */
export interface Call {
  kind: Kind;
  body?: ProjectGuidanceSave;
  answered: boolean;
  answer(): void;
  fail(message: string): void;
}

export function row(id: string, over: Partial<Row> = {}): Row {
  return { id, title: null, content: `${id} content`, enabled: true, author_kind: "human", tags: [], ...over };
}

/** The audience names of a row's tags, as the engine reads them: the rest of
 *  a tag whose lower case begins `only-`, whole. */
export function audienceNames(tags: readonly string[]): string[] {
  return tags
    .map((tag) => engineTrim(tag).toLowerCase())
    .filter((tag) => tag.startsWith("only-"))
    .map((tag) => tag.slice("only-".length));
}

/** The engine's save (`daemon-api-contract.md` §Agent MCP guidance tools):
 *  `entries` adds or changes entries, each setting the fields it carries; an
 *  entry with no id, or one whose id no row carries, is new and needs content
 *  (and, under an id, enabled); `audience` edits the row's audience tags in
 *  place; `delete` removes ids; `order` puts the ids it names first. Throws
 *  the engine's refusal. */
export function applySave(rows: Row[], body: ProjectGuidanceSave, minted: () => string): Row[] {
  if (!body || typeof body !== "object" || Array.isArray(body)) {
    throw new Error("payload must be an object.");
  }
  for (const key of Object.keys(body)) {
    if (!["entries", "delete", "order"].includes(key)) {
      throw new Error(`Unknown key(s) for this endpoint: '${key}'`);
    }
  }
  // The engine reads `tags` too, which no client of this extension sends.
  const entries: Array<ProjectGuidanceSaveEntry & { tags?: string[] }> = body.entries ?? [];
  const deleting = (body.delete ?? []).map((id) => engineTrim(id)).filter(Boolean);
  const order = body.order ? body.order.map((id) => engineTrim(id)).filter(Boolean) : undefined;
  if (order && new Set(order).size !== order.length) {
    throw new Error("order must be a list of entry ids, each once.");
  }
  for (const entry of entries) {
    const id = engineTrim(entry.id ?? "");
    if (id && deleting.includes(id)) {
      throw new Error(`Entry ${id} is both saved and deleted.`);
    }
  }
  const before = new Map(rows.map((r) => [r.id, r]));
  const state = rows.map((r) => ({ ...r, tags: [...r.tags] }));
  const added: Row[] = [];
  entries.forEach((entry, index) => {
    const id = engineTrim(entry.id ?? "") || null;
    const named = id ? `Entry ${id}` : `The entry at index ${index}`;
    if (entry.tags != null && entry.audience != null) {
      throw new Error(`${named}: send tags or audience, not both.`);
    }
    // A held tag's name is matched trimmed, as the engine matches it.
    const audience = (stored: readonly string[], current: readonly string[]): string[] => {
      const known = new Set(["main", ...ROLES.map((r) => r.role_id), ...audienceNames(stored).map(engineTrim)]);
      const wanted: string[] = [];
      for (const name of entry.audience!) {
        const text = engineTrim(name);
        if (!known.has(text.toLowerCase())) {
          throw new Error(`${named}: '${text}' is no audience: use main, or one of ${ROLES.map((r) => r.role_id).join(", ")}.`);
        }
        if (!wanted.includes(text.toLowerCase())) {
          wanted.push(text.toLowerCase());
        }
      }
      const kept = current.filter((tag) => {
        const [name] = audienceNames([tag]);
        return name === undefined || wanted.includes(engineTrim(name));
      });
      const held = new Set(audienceNames(kept).map(engineTrim));
      return [...kept, ...wanted.filter((name) => !held.has(name)).map((name) => `only-${name}`)];
    };
    const existing = id ? state.find((r) => r.id === id) : undefined;
    if (existing) {
      if ("title" in entry) {
        existing.title = engineTrim(entry.title ?? "") || null;
      }
      if (entry.content != null) {
        if (!engineTrim(entry.content)) {
          throw new Error("content must be non-empty.");
        }
        existing.content = engineTrim(entry.content);
      }
      if (entry.enabled != null) {
        existing.enabled = entry.enabled;
      }
      if (entry.tags != null) {
        existing.tags = [...entry.tags];
      }
      if (entry.audience != null) {
        existing.tags = audience(before.get(existing.id)!.tags, existing.tags);
      }
      return;
    }
    if (id && added.some((r) => r.id === id)) {
      throw new Error(`Entry ${id} is new and appears twice.`);
    }
    if (id && (entry.content == null || entry.enabled == null)) {
      throw new Error(`Entry ${id} is not in the list; it may have been deleted. A new entry needs content and enabled.`);
    }
    if (!engineTrim(String(entry.content ?? ""))) {
      throw new Error("content must be non-empty.");
    }
    added.push({
      id: id ?? minted(),
      title: engineTrim(entry.title ?? "") || null,
      content: engineTrim(String(entry.content)),
      enabled: entry.enabled ?? true,
      author_kind: "human",
      tags: entry.audience != null ? audience([], []) : [...(entry.tags ?? [])],
    });
  });
  let arranged = [...state.filter((r) => !deleting.includes(r.id)), ...added];
  if (order) {
    const named = order.filter((id) => arranged.some((r) => r.id === id));
    arranged = [
      ...named.map((id) => arranged.find((r) => r.id === id)!),
      ...arranged.filter((r) => !named.includes(r.id)),
    ];
  }
  return arranged;
}

export class Engine {
  rows: Row[];
  calls: Call[] = [];
  held = new Set<Kind>();
  /** Whether its answers carry `named_saves`. */
  namedSaves = true;
  /** The roles' answer, by the number of the roles call (from 1). */
  roles: (call: number) => unknown = () => ROLES;
  /** A save's refusal, by its body, beside the engine's own; null takes it. */
  refuse: (body: ProjectGuidanceSave) => string | null = () => null;
  renderedPath = ".openphysics/generated/project_guidance.md";
  private minted = 0;

  constructor(rows: Row[]) {
    this.rows = rows;
  }

  private list(rows: Row[]) {
    return {
      guidance_id: "guidance",
      rendered_path: this.renderedPath,
      entries: rows.map((r, ordering) => ({ ...r, tags: [...r.tags], ordering })),
      ...(this.namedSaves ? { named_saves: true } : {}),
    };
  }

  private call(kind: Kind, body?: ProjectGuidanceSave): Promise<unknown> {
    const snapshot = this.list(this.rows);
    const rolesCall = this.calls.filter((c) => c.kind === "roles").length + 1;
    return new Promise((resolve, reject) => {
      const call: Call = {
        kind,
        body: body ? JSON.parse(JSON.stringify(body)) : undefined,
        answered: false,
        answer: () => {
          call.answered = true;
          if (kind === "read") {
            resolve(snapshot);
          } else if (kind === "roles") {
            const answer = this.roles(rolesCall);
            if (answer instanceof Error) { reject(answer); } else { resolve(answer); }
          } else {
            const refusal = this.refuse(call.body!);
            if (refusal !== null) {
              reject(new Error(refusal));
              return;
            }
            try {
              this.rows = applySave(this.rows, call.body!, () => `minted-${++this.minted}`);
            } catch (error) {
              reject(error);
              return;
            }
            resolve(this.list(this.rows));
          }
        },
        fail: (message: string) => {
          call.answered = true;
          reject(new Error(message));
        },
      };
      this.calls.push(call);
      if (!this.held.has(kind)) {
        call.answer();
      }
    });
  }

  readonly client = {
    projectGuidance: () => this.call("read"),
    updateProjectGuidance: (body: ProjectGuidanceSave) => this.call("save", body),
    authoringRoles: () => this.call("roles"),
    ackAttentionItem: async () => ({ ok: true }),
  };

  of(kind: Kind): Call[] {
    return this.calls.filter((c) => c.kind === kind);
  }

  /** The earliest call of a kind not yet answered. */
  next(kind: Kind): Call {
    const call = this.of(kind).find((c) => !c.answered);
    assert.ok(call, `a ${kind} call is out`);
    return call;
  }

  saved(id: string): Row | undefined {
    return this.rows.find((r) => r.id === id);
  }
}

/** The entry a save's body names for an id. */
export function named(body: ProjectGuidanceSave | undefined, id: string): ProjectGuidanceSaveEntry | undefined {
  return (body?.entries ?? []).find((e) => e.id === id);
}
