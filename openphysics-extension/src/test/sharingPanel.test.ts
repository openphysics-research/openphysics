// Importing the vscode double first installs the `require("vscode")` hook before
// sharingPanel (which imports vscode) loads below.
import { recorded, resetVscodeMock, responses } from "./vscodeMock";
import type { SharingInspectionView } from "../panels/sharingInspectionPanel";
import { SHARING_TEXT as T } from "../sharingModel";
import { SharingPanel } from "../panels/sharingPanel";

import { strict as assert } from "node:assert";
import { mkdtemp, readdir, rm, symlink, writeFile } from "node:fs/promises";
import { readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import * as path from "node:path";
import { test, TestContext } from "node:test";
import { JSDOM } from "jsdom";
import * as vscode from "vscode";
import { makeMemento } from "./backendFixture";
import type { BackendClient } from "../backendClient";
import type { OpenPhysicsEventName, TypedEventRegistry } from "../api/typedEvents";
import type { SharingFocus } from "../sharingModel";
import type {
  SharingApplyResponse,
  SharingChoice,
  SharingTrust,
  SharingCheckpointNote,
  SharingCheckpointRow,
  SharingDiffResponse,
  SharingDraft,
  SharingOrigin,
  SharingPreview,
  SharingPreviewChoiceResponse,
  SharingProgress,
  SharingPushPreview,
  SharingUnitRef,
} from "../types";

// ---- fixtures: the payloads of daemon-api-contract.md §Sharing ----------------

const GROUP = "origin-3f9c1a7b04e2d856";
const PERSONAL = "origin-0b7e2c4d19a3f586";
const hex = (digit: string): string => digit.repeat(64);
const C_BASE = hex("1");
const C_COMPLETE = hex("2");
const C_ARRIVING = hex("3");
const C_INVALID = hex("4");
const C_UNSUPPORTED = hex("5");
const SIDE = `${GROUP}:${C_COMPLETE}`;

const ORIGINS: SharingOrigin[] = [
  {
    origin_id: GROUP,
    label: "Group calculations",
    audience: "collaborators",
    format_version: 1,
    scope_ceiling: [],
    folder: "/home/alice/Dropbox/group",
    available: true,
    attached_at: "2026-09-27T10:11:12Z",
    last_seen_at: "2026-09-27T10:44:02Z",
  },
  {
    origin_id: PERSONAL,
    label: "Laptop",
    audience: "personal",
    format_version: 1,
    scope_ceiling: ["bookkeeping", "main_agent", "preferences", "presentation", "restricted_literature", "user_notes"],
    folder: "/media/usb/personal",
    available: false,
    attached_at: "2026-09-27T09:00:00Z",
    last_seen_at: null,
  },
];

/** A checkpoint's note as the listing answers it where none was ever set. */
const NO_NOTE: SharingCheckpointNote = {
  label: "",
  label_changed_at: null,
  label_changed_by: null,
  message: "",
  message_changed_at: null,
  message_changed_by: null,
};

/** One checkpoint per arrival state, as the listing classifies them. The
 *  complete one's label is the Push's own, at its `created_at`; its message
 *  was edited by Grace since. */
const CHECKPOINTS: SharingCheckpointRow[] = [
  {
    checkpoint_id: C_COMPLETE,
    arrival: "complete",
    detail: null,
    database_modified: false,
    database_warning: null,
    collaborator_name: "Ada",
    created_at: "2026-09-27T10:30:00Z",
    created_with: { backend: "0.1.16", frontend: "0.1.16" },
    parents: [C_BASE],
    scope: [],
    note: {
      label: "Two-loop check",
      label_changed_at: "2026-09-27T10:30:00Z",
      label_changed_by: "Ada",
      message: "Agrees with the literature\nto four digits.",
      message_changed_at: "2026-09-28T08:02:40Z",
      message_changed_by: "Grace",
    },
  },
  {
    checkpoint_id: C_ARRIVING,
    arrival: "arriving",
    detail: "2 objects not yet readable",
    database_modified: false,
    database_warning: null,
    collaborator_name: "Grace",
    created_at: "2026-09-27T10:40:00Z",
    created_with: { backend: "0.1.16", frontend: null },
    parents: [C_COMPLETE],
    scope: [],
    note: NO_NOTE,
  },
  {
    checkpoint_id: C_UNSUPPORTED,
    arrival: "unsupported",
    detail: "format_version 4 is above this build's",
    database_modified: false,
    database_warning: null,
    collaborator_name: "Emmy",
    created_at: "2026-09-27T10:41:00Z",
    created_with: { backend: "0.1.20", frontend: null },
    parents: null,
    scope: null,
    note: NO_NOTE,
  },
  {
    checkpoint_id: C_INVALID,
    arrival: "invalid",
    detail: "the manifest's bytes do not hash to its name",
    database_modified: false,
    database_warning: null,
    collaborator_name: null,
    created_at: null,
    created_with: null,
    parents: null,
    scope: null,
    note: { ...NO_NOTE, label: "Torn?", label_changed_at: "2026-09-28T09:00:00Z", label_changed_by: "Bob" },
  },
];

function draftOf(originId: string, over: Partial<SharingDraft> = {}): SharingDraft {
  return {
    origin_id: originId,
    base: { checkpoint_id: C_BASE, scope: [], adopted_at: "2026-09-27T10:11:12Z" },
    scope: [],
    scope_ceiling: ORIGINS.find((origin) => origin.origin_id === originId)?.scope_ceiling ?? [],
    updated_at: "2026-09-27T10:44:02Z",
    pending_sources: [
      {
        pending_source_id: "psrc-5e1f0c9a2b7d4e36",
        source: C_COMPLETE,
        kind: "full",
        scope: [],
        revisit: false,
        research_published: false,
        considered_at: "2026-09-27T10:31:00Z",
        units: [
          {
            family: "goal",
            id: "target-12cd",
            disposition: "retained",
            substitutions: [{ family: "node", from: "node-aa11", to: "node-bb22" }],
          },
          { family: "research_file", id: '[{"kind":"project"},"write-up/old.tex"]', disposition: "rejected" },
        ],
      },
      {
        pending_source_id: "psrc-7a2b",
        source: C_BASE,
        kind: "units",
        scope: [],
        revisit: true,
        research_published: true,
        considered_at: "2026-09-27T10:35:00Z",
        units: [
          {
            family: "goal",
            id: "target-34ef",
            disposition: "retained",
            removals: [{ family: "node", id: "node-ee55", decision: "kept_flagged" }],
          },
        ],
      },
    ],
    ...over,
  };
}

/** Each origin's draft, the personal one selecting `user_notes` of its ceiling. */
function selectingNotes(originId: string): SharingDraft {
  return draftOf(originId, originId === PERSONAL ? { scope: ["user_notes"] } : {});
}

/** A Pull preview with one unresolved choice beside two that carry defaults. */
function pullPreview(over: Partial<SharingPreview> = {}): SharingPreview {
  return {
    preview_id: "prev-1111aaaa2222bbbb",
    operation: "pull",
    origin_id: GROUP,
    checkpoint_id: C_COMPLETE,
    base: C_BASE,
    scope: [],
    revisit: false,
    trust_policy: "higher",
    prefer_source: null,
    notice: null,
    comparison: { research: [C_BASE], scopes: {}, units: [], ambiguous: false },
    carried: [],
    answers: {},
    plan: {
      sources: [SIDE],
      selections: { "node:node-cc33": SIDE },
      substitutions: [],
      removals: [{ family: "node", id: "node-ee55", decision: "kept_flagged" }],
      label_renames: {},
      assessments: {},
      non_ordered: {},
      writes: { "node:node-cc33": { uid: "node-cc33", label: "C" } },
      deletions: [],
      conflicts: [],
    },
    choices: [
      {
        choice_id: "unit:node:node-aa11",
        kind: "alternatives",
        unit: { family: "node", id: "node-aa11" },
        options: ["workspace", SIDE, "keep_both"],
        selected: null,
        sources: [SIDE],
        contribution: { family: "goal", id: "target-12cd" },
        fields: ["content"],
        related: null,
      },
      {
        choice_id: "removal:node:node-ee55",
        kind: "removal",
        unit: { family: "node", id: "node-ee55" },
        options: ["kept_flagged", "deleted"],
        selected: "kept_flagged",
        sources: [SIDE],
        contribution: { family: "goal", id: "target-12cd" },
        fields: [],
        related: null,
      },
      {
        choice_id: "label:node:node-cc33",
        kind: "label",
        unit: { family: "node", id: "node-cc33" },
        options: ["suffix"],
        selected: "suffix",
        sources: [SIDE],
        contribution: { family: "goal", id: "target-12cd" },
        fields: ["label"],
        related: null,
      },
    ],
    unresolved: ["unit:node:node-aa11"],
    running_agents: { goals: [], main_sessions: [] },
    database_modified: false,
    database_warning: null,
    modified_checkpoints: [],
    ...over,
  };
}

const PUSH_PREVIEW: SharingPushPreview = {
  ok: true,
  attempt_id: "push-9c1d",
  origin_id: GROUP,
  checkpoint_id: hex("9"),
  state: "previewed",
  scope: [],
  manifest: {
    format_version: 1,
    origin: GROUP,
    collaborator_name: "Ada",
    created_at: "2026-09-27T11:00:00Z",
    scope: [],
    created_with: { backend: "0.1.16", frontend: "0.1.16" },
    database: { hash: "d".repeat(64), size: 4096, raw_size: 65536, schema_version: 4 },
    settings: { research_context: { research_question: "", conventions: [] } },
    provenance: [
      { source: C_BASE, kind: "full", scope: [], units: [], order: 0 },
      { source: C_COMPLETE, kind: "units", scope: [], units: [{ family: "goal", id: "target-12cd", disposition: "retained" }], order: 1 },
    ],
  },
  counts: { units: 2, files: 1, directories: 0 },
};

/** The daemon process answering `/health`: a held preview lives in its memory. */
const DAEMON = { ok: true, initialized: true, fingerprint_salt: "", project_fingerprint: "", pid: 4242, port: 8765 };

// ---- harness -----------------------------------------------------------------

type Call = [string, ...unknown[]];

/** A client serving the fixtures, recording every call; `over` replaces a
 *  method's answer while keeping the record. */
function fakeClient(over: Record<string, (...args: any[]) => unknown> = {}) {
  const calls: Call[] = [];
  let held: SharingPreview | undefined;
  let resolutions = 0;
  const previewIds = new Set<string>();
  const answers: Record<string, (...args: any[]) => unknown> = {
    health: () => DAEMON,
    attention: () => ({items: []}),
    sharingDiff: (left: string, right: string) => ({left, right, families: {}, database_modified: false, database_warning: null}),
    discardSharingPreview: (origin_id: string, _operation: string, preview_id: string) => ({ ok: true, origin_id, preview_id, discarded: true }),
    sharingOrigins: () => ORIGINS,
    sharingPushAttempts: () => [],
    sharingContents: (origin_id: string, checkpoint_id: string) => ({ origin_id, checkpoint_id, units: [], database_modified: false, database_warning: null }),
    sharingUnit: (origin_id: string, checkpoint_id: string, family: string, id: string) => ({ origin_id, checkpoint_id, family, id, shape: "unit", content: { label: "Raychaudhuri equation", content: "dθ/dλ = −θ²/2 − σ² − Rkk" }, database_modified: false, database_warning: null }),
    sharingPreviewChoice: (_origin: string, _operation: string, preview_id: string, choice_id: string) => {
      const unit = held?.choices.find(choice => choice.choice_id === choice_id)?.unit;
      return {preview_id, checkpoint_id: C_COMPLETE, sides: unit ? [
        {side: SIDE, role: "Selected record", ...unit, shape: "unit", content: {label: unit.name || "Calculation"}, references: []},
      ] : []};
    },
    sharingPreviewUnit: (_origin: string, _operation: string, preview_id: string, family: string, id: string) => ({
      preview_id, checkpoint_id: C_COMPLETE, sides: [{side: SIDE, role: "Selected record", family, id,
        shape: "unit", content: {id}, references: []}],
    }),
    sharingWorkspaceUnit: (family: string, id: string) => ({ family, id, shape: "unit", content: { label: "Raychaudhuri equation", content: "workspace calculation" }, database_modified: false, database_warning: null }),
    sharingCheckpoints: (originId: string) => ({ origin_id: originId, checkpoints: originId === GROUP ? CHECKPOINTS : [] }),
    sharingDraft: (originId: string) => draftOf(originId),
    sharingCheckpoint: (originId: string, checkpointId: string) => ({
      ...CHECKPOINTS.find((row) => row.checkpoint_id === checkpointId),
      origin_id: originId,
      manifest: { ...PUSH_PREVIEW.manifest, provenance: [{ source: C_BASE, kind: "full", scope: [], units: [], order: 0 }] },
    }),
    previewSharingPull: () => ({ ok: true, ...pullPreview() }),
    resolveSharingPreview: (_originId: string, _operation: string, _previewId: string, choices: Record<string, string>) => {
      const preview = held ?? pullPreview();
      return {
        ok: true, ...preview,
        answers: { ...choices },
        choices: preview.choices.map(choice => ({ ...choice, selected: choices[choice.choice_id] ?? choice.selected })),
        unresolved: preview.unresolved.filter(id => !choices[id]),
      };
    },
    previewSharingMoveBase: () => ({
      ok: true,
      ...pullPreview({
        preview_id: "prev-move",
        operation: "move_base",
        comparison: null,
        carried: [{ family: "goal", id: "target-12cd" }],
        choices: [],
        unresolved: [],
      }),
    }),
    ...over,
  };
  const client: Record<string, unknown> = {};
  for (const [name, answer] of Object.entries(answers)) {
    if (name === "sharingPreviewChoice" || name === "sharingPreviewUnit") {
      client[name] = (...args: unknown[]) => {
        calls.push([name, ...args]);
        const reply = answer(...args) as SharingPreviewChoiceResponse | Promise<SharingPreviewChoiceResponse>;
        return Promise.resolve(reply).then(result => ({
          ...result, preview_id: args[2], checkpoint_id: result.checkpoint_id ?? C_COMPLETE,
          sides: result.sides.map(row => ({references: [], ...row})),
        }));
      };
      continue;
    }
    client[name] = async (...args: unknown[]) => {
      calls.push([name, ...args]);
      let result = await answer(...args) as any;
      if (name === "resolveSharingPreview" && result?.ok && result.preview_id && previewIds.has(result.preview_id)) {
        result = { ...result, preview_id: `prev-resolution-${++resolutions}` };
      }
      if (name === "discardSharingPreview") { return result; }
      if (result?.preview) { held = result.preview; }
      else if (result?.preview_id) { held = result; }
      if (held?.preview_id) previewIds.add(held.preview_id);
      return result;
    };
  }
  const count = (name: string): number => calls.filter((call) => call[0] === name).length;
  const lastCall = (name: string): Call | undefined => [...calls].reverse().find((call) => call[0] === name);
  return { client: client as unknown as BackendClient, calls, count, lastCall };
}

/** A registry that hands each subscription back to the test to fire and await. */
function capturingRegistry() {
  const handlers = new Map<string, (payload: unknown) => unknown>();
  const registry = {
    subscribe: (name: OpenPhysicsEventName, handler: (payload: unknown) => unknown) => {
      handlers.set(name, handler);
      return () => handlers.delete(name);
    },
  } as unknown as TypedEventRegistry;
  return {
    registry,
    fire: async (name: OpenPhysicsEventName) => {
      const handler = handlers.get(name);
      assert.ok(handler, `the panel subscribes to ${name}`);
      await handler({ revision: 2 });
    },
    names: () => [...handlers.keys()].sort(),
  };
}

function postsOfType(type: string): Array<Record<string, unknown>> {
  return recorded.posted.filter(
    (m): m is Record<string, unknown> => (m as { type?: string })?.type === type
  );
}

/** Open the panel, mount its own HTML and run its inline scripts, so the markup
 *  and the runtime that binds it are exercised as a pair. */
async function mount(
  fake = fakeClient(),
  focus?: SharingFocus,
  options: {
    pollIntervalMs?: number;
    clientProvider?: () => Promise<BackendClient | undefined>;
    rememberInspection?: (subject: unknown) => void;
  } = {}
) {
  resetVscodeMock();
  const events = capturingRegistry();
  const panel = new SharingPanel(
    {
      context: {
        extensionUri: vscode.Uri.file("/ext"),
        workspaceState: makeMemento(),
      } as unknown as vscode.ExtensionContext,
      clientProvider: options.clientProvider ?? (async () => fake.client),
      appendLine: () => undefined,
      pollIntervalMs: options.pollIntervalMs,
      rememberInspection: options.rememberInspection,
    },
    events.registry
  );
  await panel.open(focus);
  return mountMainView(panel, fake, events);
}

function mountMainView(panel: SharingPanel, fake: ReturnType<typeof fakeClient>, events: ReturnType<typeof capturingRegistry>) {
  const view = recorded.webviewPanels.at(-1)!;
  const dom = new JSDOM(String(view.webview.html), { runScripts: "outside-only" });
  const posted: Array<Record<string, unknown>> = [];
  // A webview's postMessage serializes what it sends, so the host never holds
  // the webview realm's own objects; the double does the same.
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: (m: unknown) => posted.push(JSON.parse(JSON.stringify(m))),
  });
  for (const script of dom.window.document.querySelectorAll("script")) {
    const source = script.getAttribute("src");
    const code = source
      ? readFileSync(path.join(__dirname, "../../dist", source.split("/dist/")[1]), "utf8")
      : script.textContent;
    if (code?.trim()) dom.window.eval(code);
  }
  const deliver = (data: unknown): void => {
    dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data }));
  };
  let delivered = 0;
  let hold = false;
  let previewId: string | undefined;
  const sync = (): void => {
    while (!hold && delivered < view.__posts.length) {
      const message = view.__posts[delivered++];
      if (message.type === "state") previewId = message.preview?.preview_id;
      deliver(message);
    }
  };
  view.__receive({ type: "ready" });
  sync();
  const doc = dom.window.document;
  return {
    panel,
    events,
    view,
    previewId: () => previewId,
    holdPosts: (value: boolean) => { hold = value; sync(); },
    fake,
    doc,
    posted,
    sync,
    /** Drive a webview→host message, let the host settle, and re-render. */
    send: async (message: unknown) => {
      await view.__receive(message);
      await new Promise((resolve) => setImmediate(resolve));
      sync();
    },
    /** The webview's last message to the host, delivered to it. */
    forward: async () => {
      const message = posted.at(-1);
      assert.ok(message, "the webview posted a message");
      await view.__receive(message);
      await new Promise((resolve) => setImmediate(resolve));
      sync();
    },
    fire: async (name: OpenPhysicsEventName) => {
      await events.fire(name);
      sync();
    },
    subscribed: events.names,
    /** A list's row by key; a row fading out after its removal is gone. */
    row: (list: string, key: string) => list === "checkpoints"
      ? [...doc.querySelectorAll<HTMLElement>(".sh-home-row")].find(node => node.dataset.id === key)
      : [...doc.querySelectorAll(`#${list} > [data-key]:not([data-leaving])`)].find(
        (node) => node.getAttribute("data-key") === key
      ) as HTMLElement | undefined,
    choice: (choiceId: string) =>
      [...doc.querySelectorAll("#choices [data-choice-id]")].find(
        (node) => node.getAttribute("data-choice-id") === choiceId
      ) as HTMLElement | undefined,
    text: (id: string) => (doc.getElementById(id)?.textContent ?? "").replace(/\s+/g, " ").trim(),
    /** What a zone says of the action started there, beside its control. */
    outcome: (zone: string) =>
      (doc.querySelector(`[data-outcome="${zone}"]`)?.textContent ?? "").replace(/\s+/g, " ").trim(),
    /** What a history row says of the action started from it. */
    rowOutcome: (_checkpoint: string) =>
      (doc.querySelector("[data-home-outcome]")?.textContent ?? "").replace(/\s+/g, " ").trim(),
    /** A zone's working line: shown while an operation started there runs. */
    progress: (zone: string) => doc.querySelector(`[data-zone-progress="${zone}"]`) as HTMLElement,
    /** A history row's working line, while an operation started from it runs. */
    rowProgress: (_checkpoint: string) =>
      (doc.querySelector("[data-home-progress]")?.textContent ?? "").trim(),
    /** The shown preview's named list of one plan part, item by item. */
    planItems: (part: string) =>
      [...doc.querySelectorAll(`#reviewPlan [data-plan="${part}"] ul > li`)].map((node) =>
        (node.textContent ?? "").replace(/\s+/g, " ").trim()
      ),
    /** The heading of one plan part, as shown. */
    planHeading: (part: string) =>
      (doc.querySelector(`#reviewPlan [data-plan="${part}"] .sh-sub`)?.textContent ?? "").trim(),
    close: () => dom.window.close(),
  };
}

type Mounted = Awaited<ReturnType<typeof mount>>;

/** Follow a review row into the shared decision dock. */
async function selectReview(m: Mounted, choiceId: string): Promise<HTMLElement> {
  const row = m.choice(choiceId)!;
  if (row.getAttribute("aria-current") !== "true") {
    row.click();
    assert.deepEqual(m.posted.at(-1), { type: "select_review_choice", choiceId, previewId: m.previewId() });
    await m.forward();
  }
  return m.doc.getElementById("reviewDecision")!;
}

/** The inspection beside the panel: its own webview, mounted from the editor the
 *  panel opened for it, showing what the panel last posted to it. */
function inspector(m: Mounted) {
  const index = recorded.webviewPanelArgs.map(args => args[0]).lastIndexOf("openphysicsSharingInspection");
  assert.ok(index >= 0, "the inspection opened in an editor of its own");
  const view = recorded.webviewPanels[index];
  const dom = new JSDOM(String(view.webview.html), { runScripts: "outside-only" });
  const posted: Array<Record<string, unknown>> = [];
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: (message: unknown) => posted.push(JSON.parse(JSON.stringify(message))),
  });
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent && script.textContent.trim()) {
      dom.window.eval(script.textContent);
    }
  }
  view.__receive({ type: "ready" });
  let delivered = 0;
  let hold = false;
  const sync = (): void => {
    while (!hold && delivered < view.__posts.length) {
      dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data: view.__posts[delivered++] }));
    }
  };
  sync();
  const doc = dom.window.document;
  return {
    view,
    holdPosts: (value: boolean) => { hold = value; sync(); },
    args: recorded.webviewPanelArgs[index],
    doc,
    posted,
    sync,
    text: (id: string) => (doc.getElementById(id)?.textContent ?? "").replace(/\s+/g, " ").trim(),
    /** Drive one of the inspection's messages to the host, then show both views. */
    forward: async () => {
      const message = posted.at(-1);
      assert.ok(message, "the inspection posted a message");
      await view.__receive(message);
      await new Promise((resolve) => setImmediate(resolve));
      m.sync();
      sync();
    },
    close: () => dom.window.close(),
  };
}

const REQUEST_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

/** A panel operation's recorded call without the request id it sends last: a
 *  fresh id of its own, which the progress poll matches the snapshot against. */
function sent(call: Call | undefined): unknown[] {
  assert.ok(call, "the call was made");
  assert.match(String(call.at(-1)), REQUEST_ID, "the call carries the panel's request id");
  return call.slice(0, -1);
}

/** An apply call's arguments without its request id, which it carries ahead of
 *  the user's answer to loading a checkpoint whose database was changed
 *  outside OpenPhysics. */
function sentApply(call: Call | undefined): unknown[] {
  assert.ok(call, "the call was made");
  assert.match(String(call[4]), REQUEST_ID, "the call carries the panel's request id");
  return [...call.slice(0, 4), call[5]];
}

/** Prepare the fixture Pull from the complete checkpoint's own button. */
async function preparePull(m: Mounted): Promise<void> {
  await selectCheckpoint(m, C_COMPLETE);
  (m.doc.querySelector('[data-home-act="pull"]') as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), { type: "pull_preview", checkpoint: C_COMPLETE });
  await m.forward();
}

async function selectCheckpoint(m: Mounted, checkpoint: string): Promise<void> {
  const row = m.row("checkpoints", checkpoint)!;
  if (row.getAttribute("aria-pressed") !== "true") {
    row.click();
    assert.deepEqual(m.posted.at(-1), {type: "select_checkpoint", checkpoint});
    await m.forward();
  }
}

/** Answer the one unresolved choice from its own radio. */
async function answerKeepBoth(m: Mounted): Promise<void> {
  const dock = await selectReview(m, "unit:node:node-aa11");
  const radio = dock.querySelector('input[data-option="keep_both"]') as HTMLInputElement;
  radio.click();
  assert.deepEqual(m.posted.at(-1), {
    type: "answer",
    choiceId: "unit:node:node-aa11",
    answer: "keep_both",
  });
  await m.forward();
}

// ---- origins -------------------------------------------------------------------

test("each origin is listed with its folder availability and its last discovery", async () => {
  const m = await mount();
  const group = m.row("origins", GROUP)!;
  const personal = m.row("origins", PERSONAL)!;
  assert.ok(group.querySelector(".op-row-status.ok"), "an available folder reads as available");
  assert.ok(personal.querySelector(".op-row-status.bad"), "an unavailable folder reads as unavailable");
  const groupMeta = group.querySelector(".op-row-meta")!.textContent!;
  assert.match(groupMeta, /^available · \/home\/alice\/Dropbox\/group · last read 2026-09-27T10:44:02Z$/);
  const personalMeta = personal.querySelector(".op-row-meta")!.textContent!;
  assert.match(personalMeta, /^unavailable · \/media\/usb\/personal · not read yet$/);
  assert.equal(group.querySelector('[data-act="select"]')!.textContent, "Group calculations");
  assert.ok(group.querySelector(".op-row")!.classList.contains("sh-selected"), "the first origin is shown");
  m.close();
});

test("selecting an origin shows its own history and draft", async () => {
  const m = await mount();
  (m.row("origins", PERSONAL)!.querySelector('[data-act="select"]') as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), { type: "select_origin", originId: PERSONAL });
  await m.forward();
  assert.deepEqual(m.fake.lastCall("sharingCheckpoints"), ["sharingCheckpoints", PERSONAL]);
  assert.deepEqual(m.fake.lastCall("sharingDraft"), ["sharingDraft", PERSONAL]);
  assert.equal(m.doc.querySelectorAll(".sh-home-row").length, 1);
  assert.match(m.doc.querySelector(".sh-home-attention")!.textContent!, /Cannot find/);
  m.close();
});

test("an origin whose history cannot be read says why, in place of its checkpoints", async () => {
  const m = await mount(
    fakeClient({
      sharingCheckpoints: () => {
        throw new Error("Sharing origin origin-3f9c1a7b04e2d856 is unavailable.");
      },
    })
  );
  assert.match(m.doc.querySelector(".sh-home-attention")!.textContent!, /Sharing origin origin-3f9c1a7b04e2d856 is unavailable\./);
  assert.equal(m.doc.querySelectorAll(".sh-home-row").length, 1, "only the workspace remains visible");
  m.close();
});

// ---- checkpoints ---------------------------------------------------------------

test("all four arrival states render, and only a complete checkpoint offers operations; each takes a note", async () => {
  const m = await mount();
  for (const row of CHECKPOINTS) {
    await selectCheckpoint(m, row.checkpoint_id);
    const detail = m.doc.querySelector(".sh-home-detail-body")!;
    assert.ok(detail.querySelector('[data-home-act="note"]'));
    if (row.arrival === "complete") {
      for (const act of ["pull", "move", "diff", "browse"]) assert.ok(detail.querySelector(`[data-home-act="${act}"]`));
    } else {
      assert.equal(detail.querySelector('[data-home-act="pull"]'), null);
      assert.match(detail.textContent!, new RegExp(row.detail!.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
    }
  }
  m.close();
});

test("each checkpoint names the versions it was made with, the frontend where one spawned the daemon", async () => {
  const m = await mount();
  for (const [id, expected] of [[C_COMPLETE, "engine 0.1.16, extension 0.1.16"], [C_ARRIVING, "engine 0.1.16"], [C_UNSUPPORTED, "engine 0.1.20"]]) {
    await selectCheckpoint(m, id);
    assert.ok(m.doc.querySelector(".sh-home-detail-body")!.textContent!.includes(expected));
  }
  await selectCheckpoint(m, C_INVALID);
  assert.doesNotMatch(m.doc.querySelector(".sh-home-detail-body")!.textContent!, /Pushed with engine/);
  m.close();
});

const MODIFIED_WARNING =
  "The database of checkpoint 222222222222 does not match the hash its manifest names: " +
  "it appears to have been changed outside OpenPhysics.";

test("a checkpoint whose database was changed outside OpenPhysics is marked, with the daemon's warning", async () => {
  const rows = CHECKPOINTS.map(row => row.checkpoint_id === C_COMPLETE ? { ...row, database_modified: true, database_warning: MODIFIED_WARNING } : row);
  const m = await mount(fakeClient({sharingCheckpoints: originId => ({origin_id: originId, checkpoints: rows})}));
  assert.match(m.row("checkpoints", C_COMPLETE)!.textContent!, /Modified database/);
  await selectCheckpoint(m, C_COMPLETE);
  assert.ok(m.doc.querySelector(".sh-home-detail-body")!.textContent!.includes(MODIFIED_WARNING));
  assert.ok(m.doc.querySelector('[data-home-act="pull"]'));
  m.close();
});

/** A Pull preview of a checkpoint whose database was changed outside
 *  OpenPhysics, with nothing left to answer. */
function modifiedPreview(): SharingPreview {
  return pullPreview({ database_modified: true, database_warning: MODIFIED_WARNING, unresolved: [] });
}

const APPLIED: SharingApplyResponse = {
  ok: true,
  applied: true,
  origin_id: GROUP,
  checkpoint_id: C_COMPLETE,
  draft: draftOf(GROUP, { pending_sources: [] }),
  warnings: [],
};

const ASKED: SharingApplyResponse = {
  ok: false,
  errors: [{ message: MODIFIED_WARNING }],
  database_modified: true,
};

test("a preview of a modified database carries the warning, and its apply asks and sends the answer", async () => {
  const answers: SharingApplyResponse[] = [ASKED, APPLIED];
  const m = await mount(
    fakeClient({
      previewSharingPull: () => ({ ok: true, ...modifiedPreview() }),
      applySharingPull: () => answers.shift(),
    })
  );
  await preparePull(m);
  assert.equal(m.doc.querySelector("#databaseWarning [data-database-modified]")!.textContent, MODIFIED_WARNING);
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, false);

  responses.showWarningMessage.push("Load anyway");
  await m.send({ type: "apply" });

  assert.deepEqual(recorded.showWarningMessage.at(-1), [MODIFIED_WARNING, { modal: true }, "Load anyway"]);
  const applies = m.fake.calls.filter((call) => call[0] === "applySharingPull");
  assert.deepEqual(applies.map((call) => sentApply(call)), [
    ["applySharingPull", GROUP, "prev-1111aaaa2222bbbb", {}, false],
    ["applySharingPull", GROUP, "prev-1111aaaa2222bbbb", {}, true],
  ]);
  assert.notEqual(applies[0][4], applies[1][4], "each request carries its own request id");
  assert.equal(m.outcome("preview"), "Pull of Two-loop check (222222222222) applied.");
  assert.equal(m.doc.getElementById("heldPreview")!.hidden, true);
  assert.equal(m.doc.getElementById("errorLine")!.hidden, true);
  m.close();
});

test("declining to load a modified database sends nothing more and keeps the preview to apply again", async () => {
  const m = await mount(
    fakeClient({
      previewSharingPull: () => ({ ok: true, ...modifiedPreview() }),
      applySharingPull: () => ASKED,
    })
  );
  await preparePull(m);

  responses.showWarningMessage.push(undefined);
  await m.send({ type: "apply" });

  assert.equal(m.fake.count("applySharingPull"), 1);
  assert.equal(m.outcome("preview"), "Pull of Two-loop check (222222222222) not applied.");
  assert.equal(m.doc.getElementById("previewZone")!.hidden, false);
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, false);

  // Nothing remembers the answer: the next apply asks again.
  responses.showWarningMessage.push(undefined);
  await m.send({ type: "apply" });
  assert.equal(m.fake.count("applySharingPull"), 2);
  assert.equal(recorded.showWarningMessage.length, 2);
  m.close();
});

test("a preview names each other checkpoint it read that was changed, and its apply asks nothing", async () => {
  const baseWarning = MODIFIED_WARNING.replace("222222222222", "111111111111");
  const m = await mount(
    fakeClient({
      previewSharingPull: () => ({
        ok: true,
        ...pullPreview({
          unresolved: [],
          modified_checkpoints: [{ checkpoint_id: C_BASE, warning: baseWarning }],
        }),
      }),
      applySharingPull: () => APPLIED,
    })
  );
  await preparePull(m);
  assert.equal(m.doc.querySelector("#databaseWarning [data-database-modified]"), null);
  const reads = m.doc.querySelector("#databaseWarning [data-modified-reads]")!;
  assert.match(reads.textContent!, /^Also read, changed outside OpenPhysics:/);
  assert.deepEqual(
    [...reads.querySelectorAll("[data-modified-read]")].map((node) => [
      node.getAttribute("data-modified-read"),
      node.textContent,
    ]),
    [[C_BASE, baseWarning]]
  );
  await m.send({ type: "apply" });
  assert.equal(m.fake.count("applySharingPull"), 1);
  assert.equal(recorded.showWarningMessage.length, 0);
  assert.equal(m.outcome("preview"), "Pull of Two-loop check (222222222222) applied.");
  m.close();
});

test("a preview whose database verifies carries no warning and applies without a question", async () => {
  const m = await mount(fakeClient({ applySharingPull: () => APPLIED }));
  await preparePull(m);
  assert.equal(m.doc.querySelector("#databaseWarning [data-database-modified]"), null);
  await answerKeepBoth(m);
  await m.send({ type: "apply" });
  assert.equal(m.fake.count("applySharingPull"), 1);
  assert.equal(recorded.showWarningMessage.length, 0);
  m.close();
});

test("selecting a complete checkpoint reads its provenance once", async () => {
  const m = await mount();
  await selectCheckpoint(m, C_COMPLETE);
  assert.deepEqual(m.fake.lastCall("sharingCheckpoint"), ["sharingCheckpoint", GROUP, C_COMPLETE]);
  assert.match(m.doc.querySelector(".sh-home-detail-body")!.textContent!, /111111111111/);
  await m.send({type: "select_checkpoint", checkpoint: C_COMPLETE});
  assert.equal(m.fake.count("sharingCheckpoint"), 1);
  m.close();
});

// ---- draft ---------------------------------------------------------------------

test("the workspace has one source section with its base, source decisions and scope", async () => {
  const m = await mount(fakeClient({
    sharingDraft: selectingNotes,
    sharingCheckpoints: (originId: string) => ({
      origin_id: originId,
      checkpoints: originId === GROUP ? [...CHECKPOINTS, { ...CHECKPOINTS[0], checkpoint_id: C_BASE, parents: [], note: NO_NOTE }] : [],
    }),
  }));
  assert.equal(m.text("draftHeading"), "Where it comes from");
  assert.doesNotMatch(m.doc.querySelector(".sh-home-detail-body")!.textContent!, /Where it comes from|Two-loop check|111111111111/);
  assert.match(m.text("draft"), /^Built on111111111111Base set /);
  const baseTime = m.doc.querySelector<HTMLTimeElement>("#draft time")!;
  assert.equal(baseTime.dateTime, "2026-09-27T10:11:12Z");
  assert.doesNotMatch(baseTime.textContent!, /2026-09-27T/);
  const compare = m.doc.querySelector<HTMLButtonElement>('#draft [data-home-act="diff"]')!;
  compare.click();
  assert.deepEqual(m.posted.at(-1), { type: "diff", left: "workspace", right: C_BASE });
  assert.equal(m.doc.querySelectorAll("#scope input[data-scope-key]").length, 0);
  assert.equal(m.text("scopeResearch"), "Research only", "a collaborators origin's ceiling is empty");

  const full = m.row("pendingSources", "psrc-5e1f0c9a2b7d4e36")!;
  assert.equal(full.querySelector(".op-row-title")!.textContent, "Two-loop check (222222222222)");
  assert.match(full.querySelector(".op-row-meta")!.textContent!, /Pull recorded in draft · Recorded /);
  assert.equal(full.querySelector("time")!.dateTime, "2026-09-27T10:31:00Z");
  assert.match(full.querySelector('[data-act="expand"]')!.textContent!, /2 recorded decisions/);
  full.querySelector<HTMLButtonElement>('[data-home-act="select"]')!.click();
  assert.deepEqual(m.posted.at(-1), { type: "select_checkpoint", checkpoint: C_COMPLETE });
  const units = [...full.querySelectorAll(".op-row-detail > ul > li")].map((node) =>
    node.getAttribute("data-unit")
  );
  assert.deepEqual(units, ["goal:target-12cd", 'research_file:[{"kind":"project"},"write-up/old.tex"]']);
  assert.match(full.querySelector(".op-row-detail")!.textContent!, /target-12cd: retained.*node node-aa11 → node-bb22/s);
  assert.match(full.querySelector(".op-row-detail")!.textContent!, /write-up\/old\.tex"\]: rejected/);

  const revisit = m.row("pendingSources", "psrc-7a2b")!;
  assert.match(revisit.querySelector(".op-row-meta")!.textContent!, /Personal material not yet pushed · Decisions revisited/);
  assert.match(revisit.querySelector(".op-row-detail")!.textContent!, /node node-ee55: kept_flagged/);

  await m.send({ type: "select_origin", originId: PERSONAL });
  const boxes = [...m.doc.querySelectorAll<HTMLInputElement>("#scope input[data-scope-key]")];
  assert.deepEqual(
    boxes.map((box) => [box.getAttribute("data-scope-key"), box.checked]),
    [
      ["bookkeeping", false],
      ["main_agent", false],
      ["preferences", false],
      ["presentation", false],
      ["restricted_literature", false],
      ["user_notes", true],
    ],
    "one box per ceiling key, checked where the draft selects it"
  );
  m.close();
});

test("a scope box selects through the scope route, and a refusal renders with the selection unmoved", async () => {
  const m = await mount(
    fakeClient({
      sharingDraft: selectingNotes,
      selectSharingScope: () => ({
        ok: false,
        errors: [{ message: "A Push attempt of this origin is in flight." }],
      }),
    })
  );
  await m.send({ type: "select_origin", originId: PERSONAL });
  const box = m.doc.querySelector<HTMLInputElement>('#scope input[data-scope-key="user_notes"]')!;
  assert.equal(box.parentElement!.textContent!.trim(), "Your notes");
  box.focus();
  m.sync();
  assert.equal(m.doc.activeElement, box, "unrelated state keeps the scope control and its focus");
  box.click();
  assert.deepEqual(m.posted.at(-1), { type: "set_scope", scope: [] });
  await m.forward();
  assert.deepEqual(m.fake.lastCall("selectSharingScope"), ["selectSharingScope", PERSONAL, []]);
  assert.equal(m.outcome("draft"), "A Push attempt of this origin is in flight.");
  assert.equal(m.doc.getElementById("errorLine")!.hidden, true, "the banner carries no zone's outcome");
  assert.equal(
    m.doc.querySelector<HTMLInputElement>('#scope input[data-scope-key="user_notes"]')!.checked,
    true,
    "the draft's own selection is what renders"
  );
  m.close();
});

test("an accepted scope selection renders the draft the route answered", async () => {
  const m = await mount(
    fakeClient({
      sharingDraft: selectingNotes,
      selectSharingScope: (originId: string) => ({ ok: true, draft: draftOf(originId, { scope: [] }) }),
    })
  );
  await m.send({ type: "select_origin", originId: PERSONAL });
  assert.equal(
    m.doc.querySelector<HTMLInputElement>('#scope input[data-scope-key="user_notes"]')!.checked,
    true
  );
  await m.send({ type: "set_scope", scope: [] });
  assert.equal(
    m.doc.querySelector<HTMLInputElement>('#scope input[data-scope-key="user_notes"]')!.checked,
    false
  );
  assert.equal(m.doc.getElementById("errorLine")!.hidden, true);
  m.close();
});

// ---- Pull and Move Base previews ---------------------------------------------

test("a Pull preview renders every choice with its default, and the apply waits on the unresolved one", async () => {
  const m = await mount();
  await preparePull(m);
  assert.deepEqual(sent(m.fake.lastCall("previewSharingPull")), ["previewSharingPull", GROUP, C_COMPLETE, false, {}]);
  assert.equal(m.doc.getElementById("previewZone")!.hidden, false);
  assert.equal(m.text("previewTitle"), "Two-loop check");
  assert.equal(m.text("previewOperation"), "Pull");
  assert.equal(m.doc.getElementById("previewTitle")!.title, C_COMPLETE);
  assert.match(m.text("previewByline"), /^Ada · /);
  assert.doesNotMatch(m.text("previewByline"), /2026-09-27T/);
  assert.match(m.text("previewFacts"), /compared against111111111111/);
  assert.deepEqual(m.planItems("removals"), ["node-ee55: kept_flagged"]);
  assert.deepEqual(m.planItems("writes"), ["node-cc33"]);

  // Every choice, keyed whole by its opaque id, showing its default.
  const ids = [...m.doc.querySelectorAll("#choices [data-choice-id]")].map((node) =>
    node.getAttribute("data-choice-id")
  );
  assert.deepEqual(ids, ["unit:node:node-aa11", "removal:node:node-ee55", "label:node:node-cc33"], "the unresolved one first");
  const checked = async (choiceId: string) =>
    [...(await selectReview(m, choiceId)).querySelectorAll<HTMLInputElement>("input[data-option]")]
      .filter((input) => input.checked)
      .map((input) => input.getAttribute("data-option"));
  assert.deepEqual(await checked("removal:node:node-ee55"), ["kept_flagged"]);
  assert.deepEqual(await checked("label:node:node-cc33"), ["suffix"]);
  assert.deepEqual(await checked("unit:node:node-aa11"), [], "no default settles it");
  assert.deepEqual(
    [...(await selectReview(m, "unit:node:node-aa11")).querySelectorAll("input[data-option]")].map((node) =>
      node.getAttribute("data-option")
    ),
    ["workspace", SIDE, "keep_both"]
  );
  assert.ok(m.choice("unit:node:node-aa11")!.querySelector("[data-unresolved]"));
  assert.equal(m.text("reviewReady"), "1 unanswered");
  assert.deepEqual([...m.doc.querySelectorAll("#choices h3")].map(heading => heading.textContent), ["Needs your decision", "Already selected"]);
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, true);
  m.close();
});

test("review rows retain complete names and source identities when their visible labels are compact", async () => {
  const initial = pullPreview();
  const name = "A long automatic plan entry whose name remains available in full";
  const choice = { ...initial.choices[1], kind: "addition", unit: { family: "node", id: "node-long", name }, selected: SIDE };
  const m = await mount(fakeClient({ previewSharingPull: () => ({ ok: true, ...pullPreview({
    choices: [choice], unresolved: [], sides: [{ side: SIDE, origin_id: GROUP, checkpoint_id: C_COMPLETE, collaborator_name: "Ada" }],
  }) }) }));
  await preparePull(m);
  const row = m.choice(choice.choice_id)!;
  assert.equal(row.querySelector(".sh-review-choice-name bdi")!.textContent, name);
  assert.match(row.getAttribute("aria-label")!, /A long automatic plan entry/);
  assert.match(row.getAttribute("aria-label")!, /Ada · Two-loop check/);
  assert.equal(row.querySelector(".sh-review-choice-status")!.textContent, "Ada");
  assert.match(row.querySelector(".sh-review-choice-status")!.getAttribute("title")!, /Two-loop check/);
  m.close();
});

test("each offered review kind can be selected in the same dock with its engine options and default", async () => {
  const kinds = [
    "addition", "update", "alternatives", "field", "relationship", "non_ordered",
    "removal", "lock", "review", "label", "support", "overlap", "future_kind",
  ];
  const options: Record<string, string[]> = {
    removal: ["kept_flagged", "deleted"], label: ["suffix"], support: ["include", "exclude"],
    alternatives: ["workspace", SIDE, "keep_both"], future_kind: ["__proto__"],
  };
  const choices = kinds.map((kind): SharingChoice => {
    const allowed = options[kind] ?? ["workspace", SIDE];
    return { ...pullPreview().choices[0], kind, options: allowed, selected: allowed[0], default: allowed[0],
      choice_id: `${kind}:node:duplicate:label`, unit: { family: "node", id: `duplicate:${kind}`, name: "Same name" } };
  });
  const m = await mount(fakeClient({ previewSharingPull: () => ({ ok: true, ...pullPreview({ choices, unresolved: [] }) }) }));
  await preparePull(m);
  for (const choice of choices) {
    const dock = await selectReview(m, choice.choice_id);
    const radios = [...dock.querySelectorAll<HTMLInputElement>("[data-option]")];
    assert.deepEqual(radios.map((radio) => radio.dataset.option), choice.options, choice.kind);
    assert.equal(radios.find((radio) => radio.checked)?.dataset.option, choice.selected, choice.kind);
    assert.equal(dock.querySelector("[data-default]")?.closest("label")?.querySelector("input")?.dataset.option, choice.default, choice.kind);
    for (const radio of radios) {
      const hint = m.doc.getElementById(radio.getAttribute("aria-describedby")!);
      assert.ok(hint?.textContent?.trim(), `hint for ${choice.kind} / ${radio.dataset.option}`);
      if (choice.kind === "future_kind") {
        assert.equal(hint?.textContent, "Select this answer for the plan.");
      }
    }
  }
  m.close();
});

test("review options distinguish two versions from the same collaborator", async () => {
  const first = pullPreview().choices[0];
  const other = SIDE.replace(C_COMPLETE, C_BASE);
  const choice = { ...first, options: ["workspace", SIDE, other], sources: [SIDE, other] };
  const m = await mount(fakeClient({ previewSharingPull: () => ({ ok: true, ...pullPreview({
    choices: [choice], unresolved: [choice.choice_id],
    sides: [
      { side: SIDE, origin_id: GROUP, checkpoint_id: C_COMPLETE, collaborator_name: "Ada" },
      { side: other, origin_id: GROUP, checkpoint_id: C_BASE, collaborator_name: "Ada" },
    ],
  }) }) }));
  await preparePull(m);
  const dock = await selectReview(m, choice.choice_id);
  const labels = [...dock.querySelectorAll(".sh-review-option-label")];
  assert.deepEqual(labels.map((label) => label.textContent), ["Keep workspace", "Use Ada (1)’s version", "Use Ada (2)’s version"]);
  assert.match(labels[1].getAttribute("title")!, /Two-loop check/);
  assert.equal(labels[2].closest("label")!.getAttribute("title"), other);
  m.close();
});

test("selecting a different choice keeps a late held response out of its evidence", async () => {
  const late = deferred<unknown>();
  const preview = pullPreview();
  const first = preview.choices[0].choice_id, second = preview.choices[1].choice_id;
  const held = (name: string) => ({ preview_id: preview.preview_id, checkpoint_id: C_COMPLETE,
    sides: [{ side: "workspace", role: "Selected record", family: "node", id: name, shape: "unit", content: { label: name } }] });
  const m = await mount(fakeClient({ sharingPreviewChoice: (_origin: string, _operation: string, _preview: string, id: string) =>
    id === first ? late.promise : held("Second choice evidence") }));
  await preparePull(m);
  assert.match(m.text("reviewEvidence"), /Reading the held versions/);
  await selectReview(m, second);
  assert.match(m.text("reviewEvidence"), /Second choice evidence/);
  late.resolve(held("First choice evidence"));
  await new Promise((resolve) => setImmediate(resolve));
  m.sync();
  assert.doesNotMatch(m.text("reviewEvidence"), /First choice evidence/);
  m.close();
});

test("an answer is keyed by its opaque choice id and goes back whole with the apply", async () => {
  const applied: SharingApplyResponse = {
    ok: true,
    applied: true,
    origin_id: GROUP,
    checkpoint_id: C_COMPLETE,
    draft: draftOf(GROUP, { pending_sources: [] }),
    warnings: [],
  };
  const m = await mount(fakeClient({ applySharingPull: () => applied }));
  await preparePull(m);
  await answerKeepBoth(m);
  assert.equal(m.text("reviewReady"), "Ready to apply");
  const apply = m.doc.getElementById("applyPreview") as HTMLButtonElement;
  assert.equal(apply.disabled, false);
  assert.equal(apply.textContent, "Apply Pull");

  // A label choice takes a label of the user's own.
  const custom = (await selectReview(m, "label:node:node-cc33")).querySelector("input[data-label-answer]") as HTMLInputElement;
  custom.value = "C_ours";
  custom.dispatchEvent(new m.doc.defaultView!.Event("change"));
  assert.deepEqual(m.posted.at(-1), { type: "answer", choiceId: "label:node:node-cc33", answer: "C_ours" });
  await m.forward();

  apply.click();
  assert.deepEqual(m.posted.at(-1), { type: "apply" });
  await m.forward();
  assert.deepEqual(sentApply(m.fake.lastCall("applySharingPull")), [
    "applySharingPull",
    GROUP,
    "prev-resolution-2",
    { "unit:node:node-aa11": "keep_both", "label:node:node-cc33": "C_ours" },
    false,
  ]);
  assert.equal(m.doc.getElementById("heldPreview")!.hidden, true);
  assert.equal(m.outcome("preview"), "Pull of Two-loop check (222222222222) applied.");
  assert.equal(m.doc.querySelectorAll("#pendingSources > [data-key]:not([data-leaving])").length, 0, "the answered draft is shown");
  m.close();
});

test("an answer outside a choice's options is not recorded", async () => {
  const m = await mount();
  await preparePull(m);
  await m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "somebody_else" });
  await m.send({ type: "answer", choiceId: "no:such:choice", answer: "workspace" });
  assert.deepEqual(postsOfType("state").at(-1)!.answers, {});
  m.close();
});

test("an applied Pull that could not make some placements renders its warnings", async () => {
  const m = await mount(
    fakeClient({
      applySharingPull: () => ({
        ok: true,
        applied: true,
        origin_id: GROUP,
        checkpoint_id: C_COMPLETE,
        draft: draftOf(GROUP),
        warnings: [{ message: "write-up/intro.tex could not be placed: a folder occupies it." }],
      }),
    })
  );
  await preparePull(m);
  await answerKeepBoth(m);
  await m.send({ type: "apply" });
  assert.deepEqual(
    [...m.doc.querySelectorAll('[data-outcome="preview"] [data-outcome-warnings] li')].map((node) => node.textContent),
    ["write-up/intro.tex could not be placed: a folder occupies it."]
  );
  assert.equal(m.doc.getElementById("warnings")!.hidden, true, "the banner carries no zone's outcome");
  assert.match(m.outcome("preview"), /^Pull of Two-loop check \(222222222222\) applied\./);
  assert.equal(m.doc.getElementById("heldPreview")!.hidden, true);
  m.close();
});

test("a refreshed preview replaces the shown one, keeps the answers it kept, and shows its notice once", async () => {
  const notice = "The workspace changed; the preview was prepared again.";
  const refreshed = pullPreview({
    preview_id: "prev-3333cccc4444dddd",
    notice,
    choices: pullPreview().choices.map((choice) =>
      // The refresh kept the keep_both answer; the label's inputs moved, so its
      // answer was dropped and the default is back.
      choice.choice_id === "unit:node:node-aa11" ? { ...choice, selected: "keep_both" } : choice
    ),
    unresolved: [],
  });
  const answers: SharingApplyResponse[] = [
    { ok: false, errors: [{ message: notice }], preview: refreshed },
    {
      ok: true,
      applied: true,
      origin_id: GROUP,
      checkpoint_id: C_COMPLETE,
      draft: draftOf(GROUP),
      warnings: [],
    },
  ];
  const m = await mount(fakeClient({ applySharingPull: () => answers.shift() }));
  await preparePull(m);
  await answerKeepBoth(m);
  await m.send({ type: "answer", choiceId: "label:node:node-cc33", answer: "C_ours" });
  await m.send({ type: "apply" });

  assert.equal(m.doc.getElementById("previewZone")!.hidden, false);
  assert.equal(m.text("previewNotice"), notice);
  assert.equal(m.outcome("preview"), "", "the notice is shown once, with its preview");
  assert.equal(m.doc.getElementById("errorLine")!.hidden, true);
  const state = postsOfType("state").at(-1)!;
  assert.equal((state.preview as SharingPreview).preview_id, "prev-3333cccc4444dddd");
  assert.deepEqual(state.answers, { "unit:node:node-aa11": "keep_both" });
  const label = await selectReview(m, "label:node:node-cc33");
  assert.equal((label.querySelector('input[data-option="suffix"]') as HTMLInputElement).checked, true);
  assert.equal((label.querySelector("input[data-label-answer]") as HTMLInputElement).value, "");

  await m.send({ type: "apply" });
  assert.deepEqual(sentApply(m.fake.lastCall("applySharingPull")), [
    "applySharingPull",
    GROUP,
    "prev-3333cccc4444dddd",
    { "unit:node:node-aa11": "keep_both" },
    false,
  ]);
  assert.equal(m.outcome("preview"), "Pull of Two-loop check (222222222222) applied.");
  m.close();
});

test("a refreshed preview without a notice of its own shows the refusal's message", async () => {
  const moved = "The workspace or this origin's draft changed since the preview was prepared.";
  const m = await mount(
    fakeClient({
      applySharingPull: () => ({
        ok: false,
        errors: [{ message: moved }],
        preview: pullPreview({ preview_id: "prev-4444", unresolved: ["unit:node:node-aa11"] }),
      }),
    })
  );
  await preparePull(m);
  await answerKeepBoth(m);
  await m.send({ type: "apply" });
  assert.equal(m.outcome("preview"), moved);
  assert.equal(m.doc.getElementById("previewNotice")!.hidden, true);
  assert.deepEqual(postsOfType("state").at(-1)!.answers, {}, "the refresh kept no answer, so neither does the panel");
  m.close();
});

test("a refused apply renders as the route answered it, and the preview stays for a retry", async () => {
  const m = await mount(
    fakeClient({
      applySharingPull: () => ({
        ok: false,
        errors: [
          { message: "A Push attempt of origin origin-3f9c1a7b04e2d856 is objects_written." },
          { message: "Retry once it is recorded." },
        ],
      }),
    })
  );
  await preparePull(m);
  await answerKeepBoth(m);
  await m.send({ type: "apply" });
  assert.deepEqual(
    [...m.doc.querySelectorAll('[data-outcome="preview"] [data-outcome-error]')].map((node) => node.textContent),
    ["A Push attempt of origin origin-3f9c1a7b04e2d856 is objects_written.", "Retry once it is recorded."]
  );
  const state = postsOfType("state").at(-1)!;
  assert.equal((state.preview as SharingPreview).preview_id, "prev-resolution-1");
  assert.deepEqual(state.answers, { "unit:node:node-aa11": "keep_both" });
  m.close();
});

/** A Pull route answering the Revisit it was asked for; `covered` answers an
 *  ordinary Pull with the no-op. */
function revisitClient(covered: boolean, over: Record<string, (...args: any[]) => unknown> = {}) {
  return fakeClient({
    previewSharingPull: (_o: string, _c: string, revisit: boolean, trust?: SharingTrust) =>
      covered && !revisit
        ? { ok: true, noop: true }
        : {
            ok: true,
            ...pullPreview({
              revisit,
              trust_policy: trust?.policy ?? "higher",
              prefer_source: trust?.prefer_source ?? null,
            }),
          },
    ...over,
  });
}

test("an ordinary repeat Pull's already-covered answer holds no preview and offers the Revisit", async () => {
  const m = await mount(revisitClient(true));
  await preparePull(m);
  assert.equal(postsOfType("state").at(-1)!.preview, null);
  assert.equal(m.doc.getElementById("noticeLine")!.hidden, true, "the no-op is said once, by the covered answer");
  assert.equal(m.outcome("preview"), "");
  assert.equal(m.doc.getElementById("previewZone")!.hidden, false);
  assert.equal(m.doc.getElementById("heldPreview")!.hidden, true);
  assert.equal(m.doc.getElementById("coveredAnswer")!.hidden, false);
  assert.equal(m.text("coveredTitle"), "Pull of Two-loop check (222222222222)");
  assert.match(m.text("coveredAnswer"), /^Pull of Two-loop check \(222222222222\) Nothing to pull: this checkpoint is already covered\. Revisit Offer this checkpoint's material again/);

  (m.doc.getElementById("revisitCovered") as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), { type: "revisit" });
  await m.forward();
  assert.deepEqual(sent(m.fake.lastCall("previewSharingPull")), ["previewSharingPull", GROUP, C_COMPLETE, true, {}]);
  assert.equal(m.text("previewTitle"), "Two-loop check");
  assert.equal(m.text("previewOperation"), "Revisit");
  assert.equal(m.doc.getElementById("coveredAnswer")!.hidden, true);
  assert.equal(m.doc.getElementById("heldPreview")!.hidden, false);
  m.close();
});

test("the already-covered answer is dismissed like a preview, and goes with its origin", async () => {
  const m = await mount(revisitClient(true));
  await preparePull(m);
  (m.doc.getElementById("discardCovered") as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), { type: "discard_preview" });
  await m.forward();
  assert.equal(m.doc.getElementById("previewZone")!.hidden, true);

  // What it said belonged to its origin: nothing says it on the next.
  await preparePull(m);
  assert.equal(m.doc.getElementById("noticeLine")!.hidden, true);
  await m.send({ type: "select_origin", originId: PERSONAL });
  assert.equal(postsOfType("state").at(-1)!.covered, null);
  assert.equal(m.doc.getElementById("previewZone")!.hidden, true);
  assert.equal(m.doc.getElementById("noticeLine")!.hidden, true);
  m.close();
});

test("a no-op answering after a focus on another origin was queued leaves nothing on the other origin", async () => {
  const previewing = deferred<unknown>();
  const m = await mount(
    fakeClient({ sharingOrigins: () => FOCUS_ORIGINS, previewSharingPull: () => previewing.promise })
  );
  const preparing = m.send({ type: "pull_preview", checkpoint: C_COMPLETE });
  await new Promise((resolve) => setImmediate(resolve));
  await m.panel.open({ originId: PERSONAL });
  previewing.resolve({ ok: true, noop: true });
  await preparing;
  const state = postsOfType("state").at(-1)!;
  assert.equal(state.selected, PERSONAL);
  assert.equal(state.covered, null);
  assert.equal(m.doc.getElementById("noticeLine")!.hidden, true);
  assert.equal(m.doc.getElementById("previewZone")!.hidden, true);
  m.close();
});

test("an apply whose refresh finds the checkpoint covered drops the preview for the already-covered answer", async () => {
  const m = await mount(revisitClient(false, { applySharingPull: () => ({ ok: true, noop: true }) }));
  await preparePull(m);
  await m.send({ type: "prepare_policy", policy: "lower" });
  await answerKeepBoth(m);
  await m.send({ type: "apply" });
  assert.equal(postsOfType("state").at(-1)!.preview, null);
  assert.equal(m.doc.getElementById("coveredAnswer")!.hidden, false);
  assert.equal(m.outcome("preview"), "", "the covered answer says it");
  assert.equal(m.doc.getElementById("noticeLine")!.hidden, true);

  // Its Revisit is prepared under the trust the dropped preview was prepared under.
  (m.doc.getElementById("revisitCovered") as HTMLButtonElement).click();
  await m.forward();
  assert.deepEqual(sent(m.fake.lastCall("previewSharingPull")), ["previewSharingPull", GROUP, C_COMPLETE, true, { policy: "lower" }]);
  assert.equal(m.text("previewTitle"), "Two-loop check");
  assert.equal(m.text("previewOperation"), "Revisit");
  m.close();
});

test("a Pull preview prepares the Pull again as a Revisit, and a Revisit offers it no more", async () => {
  const m = await mount(revisitClient(false));
  await preparePull(m);
  assert.equal(m.doc.getElementById("revisitControl")!.hidden, false);
  assert.equal(
    m.text("revisitControl"),
    "Revisit Offer this checkpoint's material again, setting aside the decisions recorded for it."
  );
  (m.doc.getElementById("revisitPreview") as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), { type: "revisit" });
  await m.forward();
  assert.deepEqual(sent(m.fake.lastCall("previewSharingPull")), ["previewSharingPull", GROUP, C_COMPLETE, true, { policy: "higher" }]);
  assert.equal(m.text("previewTitle"), "Two-loop check");
  assert.equal(m.text("previewOperation"), "Revisit");
  assert.equal(m.doc.getElementById("revisitControl")!.hidden, true, "a Revisit is not offered again");
  await m.send({ type: "revisit" });
  assert.equal(m.fake.count("previewSharingPull"), 2);
  m.close();
});

test("an explicit Revisit from the checkpoint prepares it again", async () => {
  const m = await mount(revisitClient(false));
  await selectCheckpoint(m, C_COMPLETE);
  (m.doc.querySelector('[data-home-act="revisit"]') as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), {type: "pull_preview", checkpoint: C_COMPLETE, revisit: true});
  await m.forward();
  assert.deepEqual(sent(m.fake.lastCall("previewSharingPull")), ["previewSharingPull", GROUP, C_COMPLETE, true, {}]);
  m.close();
});

test("a Move Base preview shows what it carries and applies through the Move Base route", async () => {
  const m = await mount(
    fakeClient({
      applySharingMoveBase: () => ({
        ok: true,
        applied: true,
        origin_id: GROUP,
        checkpoint_id: C_COMPLETE,
        draft: draftOf(GROUP, { base: { checkpoint_id: C_COMPLETE, scope: [], adopted_at: null } }),
        warnings: [],
      }),
    })
  );
  await selectCheckpoint(m, C_COMPLETE);
  (m.doc.querySelector('[data-home-act="move"]') as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), { type: "move_base_preview", checkpoint: C_COMPLETE });
  await m.forward();
  assert.deepEqual(sent(m.fake.lastCall("previewSharingMoveBase")), ["previewSharingMoveBase", GROUP, C_COMPLETE, {}]);
  assert.equal(m.text("previewTitle"), "Two-loop check");
  assert.equal(m.text("previewOperation"), "Move Base");
  assert.match(m.text("reviewCarried"), /carriedtarget-12cd/);
  const apply = m.doc.getElementById("applyPreview") as HTMLButtonElement;
  assert.equal(apply.textContent, "Apply Move Base");
  apply.click();
  await m.forward();
  assert.deepEqual(sentApply(m.fake.lastCall("applySharingMoveBase")), ["applySharingMoveBase", GROUP, "prev-move", {}, false]);
  assert.equal(m.fake.count("applySharingPull"), 0);
  assert.equal(m.outcome("preview"), "Move Base of Two-loop check (222222222222) applied.");
  assert.match(m.text("draft"), /^Built onTwo-loop check \(222222222222\)/);
  m.close();
});

test("a refused preview renders as the route answered it", async () => {
  const m = await mount(
    fakeClient({
      previewSharingPull: () => ({
        ok: false,
        errors: [{ message: "Checkpoint 333333333333 is arriving." }],
      }),
    })
  );
  await m.send({ type: "pull_preview", checkpoint: C_ARRIVING });
  assert.equal(m.rowOutcome(C_ARRIVING), "Checkpoint 333333333333 is arriving.", "said on the row it was asked from");
  assert.equal(m.doc.getElementById("errorLine")!.hidden, true);
  assert.equal(m.doc.getElementById("previewZone")!.hidden, true);
  m.close();
});

// ---- running agents (R51) ------------------------------------------------------------

test("every Pull and Move Base preview asks that no agents run while it is performed", async () => {
  const m = await mount();
  await preparePull(m);
  const pull = m.doc.querySelector("#agentsWarning [data-agents]")!;
  assert.equal(pull.getAttribute("data-agents"), "none");
  assert.equal(pull.textContent, "Make sure no agents are running while this Pull is applied.");
  await m.send({ type: "move_base_preview", checkpoint: C_COMPLETE });
  assert.equal(m.doc.querySelector("#agentsWarning [data-agents]")!.getAttribute("data-agents"), "none");
  assert.equal(m.text("agentsWarning"), "Make sure no agents are running while this Move Base is applied.");
  m.close();
});

test("a preview answered without running agents, or with null, asks that none run", async () => {
  const { running_agents: _absent, ...bare } = pullPreview();
  for (const preview of [bare, pullPreview({ running_agents: null as unknown as SharingPreview["running_agents"] })]) {
    const m = await mount(fakeClient({ previewSharingPull: () => ({ ok: true, ...preview }) }));
    await preparePull(m);
    assert.equal(m.doc.querySelector("#agentsWarning [data-agents]")!.getAttribute("data-agents"), "none");
    assert.equal(m.text("agentsWarning"), "Make sure no agents are running while this Pull is applied.");
    assert.equal(m.row("checkpoints", C_COMPLETE)!.hidden, false, "the rest of the panel renders");
    m.close();
  }
});

test("a preview taken while agents run names each, emphatically, and holds nothing back", async () => {
  const running = { goals: [{ id: "target-12cd", label: "Horizon" }], main_sessions: ["sess-7f3a91"] };
  const m = await mount(
    fakeClient({ previewSharingPull: () => ({ ok: true, ...pullPreview({ running_agents: running }) }) })
  );
  await preparePull(m);
  const block = m.doc.querySelector("#agentsWarning [data-agents]")!;
  assert.equal(block.getAttribute("data-agents"), "running");
  assert.ok(block.classList.contains("warnings"), "shown as a warning");
  assert.equal(
    block.querySelector("strong")!.textContent,
    "Agents are running. Stop them, and make sure none are running while this Pull is applied:"
  );
  assert.deepEqual(
    [...block.querySelectorAll("li")].map((item) => item.textContent),
    ["Goal Horizon (target-12cd), in flight", "Main session sess-7f3a91, in a turn"]
  );
  await answerKeepBoth(m);
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, false);
  m.close();
});

test("a preview an apply refreshed names the agents running when it was taken again", async () => {
  const refreshed = pullPreview({
    preview_id: "prev-refreshed",
    notice: "The workspace changed; the preview was prepared again.",
    running_agents: { goals: [], main_sessions: ["sess-7f3a91"] },
  });
  const m = await mount(
    fakeClient({ applySharingPull: () => ({ ok: false, errors: [{ message: "moved" }], preview: refreshed }) })
  );
  await preparePull(m);
  assert.equal(m.doc.querySelector("#agentsWarning [data-agents]")!.getAttribute("data-agents"), "none");
  await answerKeepBoth(m);
  await m.send({ type: "apply" });
  assert.equal(m.doc.querySelector("#agentsWarning [data-agents]")!.getAttribute("data-agents"), "running");
  assert.deepEqual(
    [...m.doc.querySelectorAll("#agentsWarning li")].map((item) => item.textContent),
    ["Main session sess-7f3a91, in a turn"]
  );
  m.close();
});

// ---- what a preview installs, by name ---------------------------------------------

/** A Move Base plan in the shape `reconcile.py` builds: a node whose copies'
 *  assessments differ (the result keeps the workspace's approval over the
 *  target's withdrawal, and the target's concern stays with its evidence), a
 *  non-ordered value, a rename, identity events, deletions and writes. */
function planPreview(): SharingPreview {
  return pullPreview({
    preview_id: "prev-plan",
    operation: "move_base",
    comparison: null,
    carried: [{ family: "goal", id: "target-12cd" }],
    plan: {
      sources: [SIDE],
      selections: {},
      substitutions: [{ family: "node", from: "node-aa11", to: "node-bb22" }],
      removals: [{ family: "node", id: "node-ee55", decision: "kept_flagged" }],
      label_renames: { "node:node-dd44": "D_ab12cd" },
      assessments: {
        "node-cc33": {
          review_state: "local_verified",
          reviewed_at: "2026-09-27T09:00:00Z",
          reviewed_by: "human",
          locked: false,
          concern: { reason: "withdrawn upstream" },
          concerns: [
            { side: SIDE, reason: "withdrawn upstream" },
            { cause: "alternative", source: SIDE, counterpart: "node-ff66" },
          ],
          selected: "workspace",
          candidates: {
            workspace: { review_state: "local_verified", locked: false, applies: true },
            [SIDE]: { review_state: "unreviewed", locked: true, applies: true },
          },
        },
      },
      non_ordered: {
        "goal:target-12cd": {
          fields: ["state"],
          selected: SIDE,
          candidates: { workspace: { state: "active" }, [SIDE]: { state: "completed" } },
        },
      },
      writes: { "node:node-cc33": {}, "goal:target-12cd": {} },
      deletions: [
        { family: "node", id: "node-gone1" },
        { family: "goal", id: "target-gone2" },
      ],
      conflicts: [],
    },
    choices: [],
    unresolved: [],
  });
}

test("a preview lists each node's trust selection: the selected review, every side's candidate, the concern evidence kept", async () => {
  const m = await mount(fakeClient({ previewSharingMoveBase: () => ({ ok: true, ...planPreview() }) }));
  await m.send({ type: "move_base_preview", checkpoint: C_COMPLETE });
  assert.equal(m.planHeading("assessments"), "Review and trust (1)");
  const [node] = [...m.doc.querySelectorAll('#previewFacts [data-plan="assessments"] > ul > li')];
  // What the result takes, and from which side.
  assert.match(node.textContent!, /^node-cc33: local_verified · selected workspace · concern: withdrawn upstream/);
  const [candidates, concerns] = [...node.querySelectorAll(".sh-line")].map((part) => part.textContent!);
  // A side by its collaborator and its checkpoint's label, as the history lists them.
  assert.equal(
    candidates,
    "candidatesworkspace local_verified (applies) · Ada · Two-loop check (222222222222) unreviewed locked (applies)"
  );
  assert.equal(
    concerns,
    "concernsAda · Two-loop check (222222222222): withdrawn upstream; alternative Ada · Two-loop check (222222222222) node-ff66"
  );
  m.close();
});

test("a preview names its non-ordered values, renames, identity events, deletions and writes", async () => {
  const m = await mount(fakeClient({ previewSharingMoveBase: () => ({ ok: true, ...planPreview() }) }));
  await m.send({ type: "move_base_preview", checkpoint: C_COMPLETE });
  assert.equal(m.planHeading("non_ordered"), "Non-ordered values (1)");
  // A unit the view gives no name is named by its identity.
  const [nonOrdered] = m.planItems("non_ordered");
  assert.match(nonOrdered, /^target-12cd · selected Ada · Two-loop check \(222222222222\)/);
  assert.match(nonOrdered, /candidatesworkspace state=active · Ada · Two-loop check \(222222222222\) state=completed$/);
  assert.deepEqual(m.planItems("label_renames"), ["node-dd44 from Ada · Two-loop check (222222222222) arrives as D_ab12cd."]);
  assert.deepEqual(m.planItems("substitutions"), ["node-aa11 from Ada · Two-loop check (222222222222) arrives as node-bb22."]);
  assert.deepEqual(m.planItems("removals"), ["node-ee55: kept_flagged"]);
  assert.equal(m.planHeading("deletions"), "Deletions (2)");
  assert.deepEqual(m.planItems("deletions"), ["node-gone1", "target-gone2"]);
  assert.deepEqual(m.planItems("writes"), ["target-12cd", "node-cc33"]);
  // The Move Base installs with no choice to answer: the named lists are what
  // the user confirms by applying.
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, false);
  m.close();
});

test("a plan part with nothing in it is left out", async () => {
  const m = await mount();
  await preparePull(m);
  for (const part of ["assessments", "non_ordered", "label_renames", "substitutions", "deletions"]) {
    assert.equal(m.doc.querySelector(`#reviewPlan [data-plan="${part}"]`), null, part);
  }
  m.close();
});

test("large plans show named writes up front and keep the expanded list open across updates", async () => {
  const preview = planPreview();
  preview.plan.writes["change_event:history-extra"] = {};
  const m = await mount(fakeClient({ previewSharingMoveBase: () => ({ ok: true, ...preview }) }));
  await m.send({ type: "move_base_preview", checkpoint: C_COMPLETE });
  const writes = m.doc.querySelector('#reviewPlanChanges [data-plan="writes"]')!;
  assert.equal(writes.querySelectorAll(":scope > ul > li").length, 2);
  const overflow = writes.querySelector("details")!;
  assert.equal(overflow.open, false);
  assert.equal(overflow.querySelector("summary")!.textContent, "+1 more");
  overflow.querySelector("summary")!.click();
  assert.equal(overflow.open, true);
  await m.fire("sharing_checkpoints_changed");
  assert.equal(writes.querySelector("details"), overflow);
  assert.equal(overflow.open, true);
  assert.deepEqual(m.planItems("writes"), ["target-12cd", "node-cc33", "history-extra"]);
  m.close();
});

// ---- the choices keep what the user is typing ----------------------------------

test("a label being typed keeps its text and focus across an unrelated update", async () => {
  const m = await mount();
  await preparePull(m);
  const input = (await selectReview(m, "label:node:node-cc33")).querySelector("input[data-label-answer]") as HTMLInputElement;
  input.focus();
  input.value = "my_lab";
  await m.fire("sharing_checkpoints_changed");
  await m.fire("sharing_draft_changed");
  const after = m.doc.getElementById("reviewDecision")!.querySelector("input[data-label-answer]") as HTMLInputElement;
  assert.equal(after, input, "the choice's row was left in place");
  assert.equal(after.value, "my_lab");
  assert.equal(m.doc.activeElement, after);
  m.close();
});

test("only the choice an answer changed is rebuilt", async () => {
  const m = await mount();
  await preparePull(m);
  const removal = m.choice("removal:node:node-ee55")!;
  const alternatives = m.choice("unit:node:node-aa11")!;
  await answerKeepBoth(m);
  assert.equal(m.choice("removal:node:node-ee55"), removal);
  assert.notEqual(m.choice("unit:node:node-aa11"), alternatives);
  assert.equal(
    ((await selectReview(m, "unit:node:node-aa11")).querySelector('input[data-option="keep_both"]') as HTMLInputElement).checked,
    true
  );
  m.close();
});

test("a committed label keeps the focus when its row is rebuilt with the answer", async () => {
  const m = await mount();
  await preparePull(m);
  const input = (await selectReview(m, "label:node:node-cc33")).querySelector("input[data-label-answer]") as HTMLInputElement;
  input.focus();
  input.value = "C_ours";
  input.dispatchEvent(new m.doc.defaultView!.Event("change"));
  await m.forward();
  const after = m.doc.getElementById("reviewDecision")!.querySelector("input[data-label-answer]") as HTMLInputElement;
  assert.equal(after.value, "C_ours");
  assert.equal(m.doc.activeElement, after);
  m.close();
});

// ---- the trust policy a preview is prepared under -----------------------------------

/** A preview answering the trust it was asked for, as U16's routes do. */
function policyClient(over: Record<string, (...args: any[]) => unknown> = {}) {
  const answer = (operation: "pull" | "move_base", revisit: boolean, trust?: SharingTrust) => ({
    ok: true,
    ...pullPreview({
      preview_id: `prev-${operation}-${trust?.policy ?? "higher"}`,
      operation,
      revisit,
      trust_policy: trust?.policy ?? "higher",
      prefer_source: trust?.prefer_source ?? null,
      ...(operation === "move_base" ? { comparison: null, choices: [], unresolved: [] } : {}),
    }),
  });
  return fakeClient({
    previewSharingPull: (_o: string, _c: string, revisit: boolean, trust?: SharingTrust) =>
      answer("pull", revisit, trust),
    previewSharingMoveBase: (_o: string, _c: string, trust?: SharingTrust) => answer("move_base", false, trust),
    ...over,
  });
}

test("the policy control shows the preview's policy and prepares it again under another", async () => {
  const m = await mount(policyClient());
  await preparePull(m);
  assert.match(m.text("previewBasics"), /When reviews differHigher trust/);
  const policy = m.doc.getElementById("policySelect") as HTMLSelectElement;
  assert.deepEqual(
    [...policy.options].map((option) => [option.value, option.textContent]),
    [
      ["higher", "Higher trust"],
      ["lower", "Lower trust"],
      ["prefer_source", "Prefer a source"],
      ["individual", "Review individually"],
    ]
  );
  assert.equal(policy.value, "higher");
  assert.equal(policy.getAttribute("aria-describedby"), "policyHint");
  assert.equal(m.text("policyHint"), "Selects the highest applicable review state.");
  const again = m.doc.getElementById("preparePolicy") as HTMLButtonElement;
  assert.equal(again.disabled, true, "nothing to prepare again under the same policy");
  assert.equal(m.doc.getElementById("preferSourceLabel")!.hidden, true);

  policy.value = "lower";
  policy.dispatchEvent(new m.doc.defaultView!.Event("change"));
  assert.equal(m.text("policyHint"), "Selects the lowest applicable review state.");
  assert.equal(again.disabled, false);
  again.click();
  assert.deepEqual(m.posted.at(-1), { type: "prepare_policy", policy: "lower" });
  await m.forward();
  assert.deepEqual(sent(m.fake.lastCall("previewSharingPull")), ["previewSharingPull", GROUP, C_COMPLETE, false, { policy: "lower" }]);
  assert.equal((postsOfType("state").at(-1)!.preview as SharingPreview).preview_id, "prev-pull-lower");
  assert.equal((m.doc.getElementById("policySelect") as HTMLSelectElement).value, "lower");
  assert.match(m.text("previewBasics"), /When reviews differLower trust/);
  m.close();
});

test("under prefer_source the control offers the preview's incoming sides and sends the one chosen", async () => {
  const m = await mount(policyClient());
  await preparePull(m);
  const policy = m.doc.getElementById("policySelect") as HTMLSelectElement;
  policy.value = "prefer_source";
  policy.dispatchEvent(new m.doc.defaultView!.Event("change"));
  assert.match(m.text("policyHint"), /when it applies\. Otherwise uses Higher trust/);
  assert.equal(m.doc.getElementById("preferSourceLabel")!.hidden, false);
  const side = m.doc.getElementById("preferSourceSelect") as HTMLSelectElement;
  assert.deepEqual(
    [...side.options].map((option) => [option.value, option.textContent, option.title]),
    [[SIDE, "Ada · Two-loop check (222222222222)", SIDE]]
  );
  (m.doc.getElementById("preparePolicy") as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), { type: "prepare_policy", policy: "prefer_source", preferSource: SIDE });
  await m.forward();
  assert.deepEqual(sent(m.fake.lastCall("previewSharingPull")), [
    "previewSharingPull",
    GROUP,
    C_COMPLETE,
    false,
    { policy: "prefer_source", prefer_source: SIDE },
  ]);
  // The preferred source is shown by its collaborator and checkpoint, whole in the tooltip.
  const shown = [...m.doc.querySelectorAll("#previewBasics .sh-side")].find((node) => node.getAttribute("title") === SIDE);
  assert.ok(shown, "the preferred source is named as a side");
  assert.match(m.text("previewBasics"), /Prefer a source · preferred source Ada · Two-loop check \(222222222222\)/);
  m.close();
});

test("a Revisit and a Move Base are prepared again as what they are", async () => {
  const m = await mount(policyClient());
  await preparePull(m);
  await m.send({ type: "prepare_policy", policy: "prefer_source", preferSource: SIDE });
  // The Revisit keeps the preview's trust policy and its preferred side ...
  await m.send({ type: "revisit" });
  assert.deepEqual(sent(m.fake.lastCall("previewSharingPull")), [
    "previewSharingPull",
    GROUP,
    C_COMPLETE,
    true,
    { policy: "prefer_source", prefer_source: SIDE },
  ]);
  // ... and the policy control keeps the Revisit.
  await m.send({ type: "prepare_policy", policy: "individual" });
  assert.deepEqual(sent(m.fake.lastCall("previewSharingPull")), [
    "previewSharingPull",
    GROUP,
    C_COMPLETE,
    true,
    { policy: "individual" },
  ]);
  await m.send({ type: "move_base_preview", checkpoint: C_COMPLETE });
  await m.send({ type: "prepare_policy", policy: "lower" });
  assert.deepEqual(sent(m.fake.lastCall("previewSharingMoveBase")), [
    "previewSharingMoveBase",
    GROUP,
    C_COMPLETE,
    { policy: "lower" },
  ]);
  assert.equal(m.text("previewTitle"), "Two-loop check");
  assert.equal(m.text("previewOperation"), "Move Base");
  m.close();
});

test("a policy request the host cannot honour prepares nothing", async () => {
  const m = await mount(policyClient());
  await preparePull(m);
  await m.send({ type: "prepare_policy", policy: "strongest" });
  await m.send({ type: "prepare_policy", policy: "prefer_source" });
  assert.equal(m.fake.count("previewSharingPull"), 1);
  m.close();
});

test("a policy being chosen survives an unrelated update", async () => {
  const m = await mount(policyClient());
  await preparePull(m);
  const policy = m.doc.getElementById("policySelect") as HTMLSelectElement;
  policy.value = "individual";
  policy.dispatchEvent(new m.doc.defaultView!.Event("change"));
  await m.fire("sharing_checkpoints_changed");
  assert.equal(m.doc.getElementById("policySelect"), policy);
  assert.equal(policy.value, "individual");
  assert.equal((m.doc.getElementById("preparePolicy") as HTMLButtonElement).disabled, false);
  m.close();
});

test("an individual preview offers each review disagreement with its sides as options", async () => {
  const review: SharingChoice = {
    choice_id: "review:node-cc33",
    kind: "review",
    unit: { family: "node", id: "node-cc33" },
    options: ["workspace", SIDE],
    selected: null,
    sources: [SIDE],
    contribution: null,
    fields: [],
    related: null,
  };
  const m = await mount(
    fakeClient({
      previewSharingPull: () => ({
        ok: true,
        ...pullPreview({ trust_policy: "individual", choices: [review], unresolved: [review.choice_id] }),
      }),
    })
  );
  await preparePull(m);
  const row = m.choice("review:node-cc33")!;
  assert.deepEqual(
    [...(await selectReview(m, review.choice_id)).querySelectorAll("input[data-option]")].map((input) => input.getAttribute("data-option")),
    ["workspace", SIDE]
  );
  assert.ok(row.querySelector("[data-unresolved]"));
  m.close();
});

test("an apply whose answers leave a choice unresolved answers the preview to apply next, with the raised choice", async () => {
  // U16: the answers are applied into a preview under a fresh id, the choice
  // they raise shown with its options, the notice naming what is still open.
  const raisedId = `support:node:node-aa11@${SIDE}:node:node-a0`;
  const raised: SharingChoice = {
    choice_id: raisedId,
    kind: "support",
    unit: { family: "node", id: "node-aa11" },
    options: ["include", "exclude"],
    selected: null,
    sources: [SIDE],
    contribution: null,
    fields: ["dependencies"],
    related: { family: "node", id: "node-a0" },
  };
  const notice = `1 choice(s) are unresolved: ${raisedId}.`;
  const answered = pullPreview({
    preview_id: "prev-answered",
    notice,
    choices: [
      ...pullPreview().choices.map((choice) =>
        choice.choice_id === "unit:node:node-aa11" ? { ...choice, selected: "keep_both" } : choice
      ),
      raised,
    ],
    unresolved: [raisedId],
  });
  const answers: SharingApplyResponse[] = [
    { ok: false, errors: [{ message: notice }], preview: answered },
    { ok: true, applied: true, origin_id: GROUP, checkpoint_id: C_COMPLETE, draft: draftOf(GROUP), warnings: [] },
  ];
  const m = await mount(fakeClient({ applySharingPull: () => answers.shift() }));
  await preparePull(m);
  await answerKeepBoth(m);
  await m.send({ type: "apply" });

  assert.equal(m.text("previewNotice"), notice);
  assert.equal(m.doc.getElementById("errorLine")!.hidden, true, "the notice is shown once");
  const row = m.choice(raisedId)!;
  assert.ok(row.classList.contains("sh-open"), "the raised choice is shown, unresolved");
  assert.deepEqual(
    [...(await selectReview(m, raisedId)).querySelectorAll("input[data-option]")].map((input) => input.getAttribute("data-option")),
    ["include", "exclude"]
  );
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, true);
  assert.deepEqual(postsOfType("state").at(-1)!.answers, { "unit:node:node-aa11": "keep_both" });

  (m.doc.querySelector('#reviewDecision input[data-option="include"]') as HTMLInputElement).click();
  await m.forward();
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, false);
  await m.send({ type: "apply" });
  assert.deepEqual(sentApply(m.fake.lastCall("applySharingPull")), [
    "applySharingPull",
    GROUP,
    "prev-resolution-2",
    { "unit:node:node-aa11": "keep_both", [raisedId]: "include" },
    false,
  ]);
  assert.equal(m.outcome("preview"), "Pull of Two-loop check (222222222222) applied.");
  m.close();
});

// ---- Push ----------------------------------------------------------------------

test("a Push preview renders what it would publish, and the Push is confirmed before it is sent", async () => {
  const m = await mount(
    fakeClient({
      previewSharingPush: () => PUSH_PREVIEW,
      confirmSharingPush: () => ({
        ok: true,
        attempt_id: "push-9c1d",
        origin_id: GROUP,
        checkpoint_id: hex("9"),
        state: "recorded",
        folder: "/home/alice/Dropbox/group",
        transport: null,
        draft: draftOf(GROUP, { base: { checkpoint_id: hex("9"), scope: [], adopted_at: null }, pending_sources: [] }),
      }),
    })
  );
  (m.doc.getElementById("collaboratorName") as HTMLInputElement).value = "Ada";
  (m.doc.getElementById("preparePush") as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), { type: "push_preview", collaboratorName: "Ada", label: "", message: "" });
  await m.forward();
  assert.deepEqual(sent(m.fake.lastCall("previewSharingPush")), ["previewSharingPush", GROUP, "Ada", undefined, {}]);
  const preview = m.text("pushPreview");
  assert.equal(m.text("pushSheetHeading"), "Push of 999999999999");
  assert.doesNotMatch(preview, /statepreviewed/);
  assert.match(preview, /pushed research snapshot is permanent/);
  assert.match(preview, /edit its title and message later/);
  assert.match(preview, /Built on111111111111/);
  assert.match(preview, /Carried fromTwo-loop check \(222222222222\) \(1 unit\)/);
  assert.match(preview, /Group calculations/);
  assert.match(preview, /2 units · 1 file · 0 directories/);
  assert.equal(m.doc.getElementById("pushForm")!.hidden, true);
  assert.equal(m.doc.getElementById("confirmPush")!.textContent, "Push checkpoint");
  await m.send({ type: "push_confirm", attemptId: "older-attempt" });
  assert.equal(m.fake.count("confirmSharingPush"), 0, "a stale sheet cannot confirm a different attempt");

  (m.doc.getElementById("confirmPush") as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), { type: "push_confirm", attemptId: "push-9c1d" });
  await m.forward();
  assert.equal(recorded.showWarningMessage.length, 0, "the in-panel sheet is the confirmation");
  assert.deepEqual(sent(m.fake.lastCall("confirmSharingPush")), ["confirmSharingPush", GROUP, "push-9c1d"]);
  assert.equal(m.doc.getElementById("pushPreview")!.hidden, true);
  assert.equal(m.outcome("push"), "Pushed 999999999999");
  assert.equal(m.doc.getElementById("noticeLine")!.hidden, true, "the banner carries no zone's outcome");
  const result = m.text("pushResult");
  assert.match(result, /^staterecorded/);
  assert.match(result, /folder\/home\/alice\/Dropbox\/group/);
  assert.match(result, /transportnot reported/, "local publication is reported apart from transport");
  assert.match(m.text("draft"), /^Built on999999999999/);
  // The name the preview carried is offered again next time.
  assert.equal(postsOfType("state").at(-1)!.collaboratorName, "Ada");
  m.close();
});

test("a refused Push confirmation renders its attempt; an abandoned one leaves no Push to confirm", async () => {
  const m = await mount(
    fakeClient({
      previewSharingPush: () => PUSH_PREVIEW,
      confirmSharingPush: () => ({
        ok: false,
        errors: [{ message: "The draft of this origin changed since the Push preview." }],
        attempt: { attempt_id: "push-9c1d", checkpoint_id: hex("9"), state: "abandoned", detail: null },
      }),
    })
  );
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  assert.equal(m.outcome("push"), "The draft of this origin changed since the Push preview.");
  assert.equal(m.doc.querySelector("#pushAttempt [data-attempt-state]")!.textContent, "abandoned");
  assert.equal(m.doc.getElementById("pushPreview")!.hidden, true);
  m.close();
});

test("Push inputs retire the prepared attempt and each origin keeps its composer and name", async () => {
  const m = await mount(fakeClient({ previewSharingPush: () => PUSH_PREVIEW }));
  const name = field(m, "collaboratorName");
  const title = field(m, "pushLabel");
  name.value = "Ada";
  title.value = "Work in progress";
  title.dispatchEvent(new m.doc.defaultView!.Event("input", { bubbles: true }));
  await m.forward();
  await m.send({ type: "push_preview", collaboratorName: "Ada", label: "Work in progress" });
  assert.equal(m.doc.getElementById("pushPreview")!.hidden, false);
  title.value = "Edited";
  title.dispatchEvent(new m.doc.defaultView!.Event("input", { bubbles: true }));
  await m.forward();
  assert.equal(m.doc.getElementById("pushPreview")!.hidden, true);
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  assert.equal(m.fake.count("confirmSharingPush"), 0);
  await m.send({ type: "select_origin", originId: PERSONAL });
  assert.equal(field(m, "pushLabel").value, "");
  await m.send({ type: "push_preview", collaboratorName: "Bob" });
  await m.send({ type: "select_origin", originId: GROUP });
  assert.equal(field(m, "pushLabel").value, "Edited");
  assert.equal(postsOfType("state").at(-1)!.collaboratorName, "Ada");
  await m.send({ type: "select_origin", originId: PERSONAL });
  assert.equal(postsOfType("state").at(-1)!.collaboratorName, "Bob");
  m.close();
});

test("Push sheet shows both roles of a merged provenance entry", async () => {
  const merged = { ...PUSH_PREVIEW, manifest: { ...PUSH_PREVIEW.manifest, provenance: [
    { source: C_BASE, kind: "full" as const, order: 1, scope: [], units: [], adopted_scope: [], considered_scope: [], considered_kind: "full" as const },
  ] } };
  const m = await mount(fakeClient({ previewSharingPush: () => merged }));
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  assert.match(m.text("pushPreview"), /Built on · Considered111111111111/);
  m.close();
});

test("message smart fields keep raw text locally until Push or note Save", async () => {
  const m = await mount(fakeClient({ previewSharingPush: () => PUSH_PREVIEW }));
  const editor = field(m, "pushMessage");
  (m.doc.querySelector('#pushMessageHost .op-sf-view') as HTMLElement).click();
  editor.value = "Energy $E=mc^2$";
  editor.dispatchEvent(new m.doc.defaultView!.Event("input", { bubbles: true }));
  editor.blur();
  assert.equal(m.fake.count("setSharingNote"), 0);
  assert.equal(m.fake.count("previewSharingPush"), 0);
  field(m, "collaboratorName").value = "Ada";
  (m.doc.getElementById("preparePush") as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), { type: "push_preview", collaboratorName: "Ada", label: "", message: "Energy $E=mc^2$" });
  await m.forward();
  assert.deepEqual(sent(m.fake.lastCall("previewSharingPush")), ["previewSharingPush", GROUP, "Ada", undefined, { message: "Energy $E=mc^2$" }]);
  m.close();
});

test("an origin's publisher name can be set before preparing a Push", async () => {
  const m = await mount();
  const name = field(m, "collaboratorName");
  name.value = "Ada";
  name.dispatchEvent(new m.doc.defaultView!.Event("input", { bubbles: true }));
  name.dispatchEvent(new m.doc.defaultView!.Event("change", { bubbles: true }));
  await m.forward();
  await openNote(m, C_COMPLETE);
  assert.equal(field(m, "noteName").value, "Ada");
  await m.send({ type: "select_origin", originId: PERSONAL });
  assert.equal(field(m, "collaboratorName").value, "");
  await m.send({ type: "select_origin", originId: GROUP });
  assert.equal(field(m, "collaboratorName").value, "Ada");
  m.close();
});

test("the prepared Push sheet takes focus once and retains it on refresh", async () => {
  const m = await mount(fakeClient({ previewSharingPush: () => PUSH_PREVIEW }));
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  const heading = m.doc.getElementById("pushSheetHeading");
  assert.ok(heading);
  assert.equal(m.doc.activeElement, heading);
  await m.fire("sharing_origins_changed");
  assert.equal(m.doc.getElementById("pushSheetHeading"), heading);
  assert.equal(m.doc.activeElement, heading);
  m.close();
});

test("the toolbar changes the publisher for the selected origin", async () => {
  const m = await mount();
  assert.match(m.text("originStatus"), /Collaborators/);
  field(m, "toolbarNameInput").value = "Ada";
  (m.doc.getElementById("saveToolbarName") as HTMLButtonElement).click();
  await m.forward();
  assert.equal(m.text("nameMenuTitle"), "Pushing as Ada");
  await openNote(m, C_COMPLETE);
  assert.equal(field(m, "noteName").value, "Ada");
  m.close();
});

test("a Push the folder left unverified stays for a retry of the same attempt", async () => {
  const m = await mount(
    fakeClient({
      previewSharingPush: () => PUSH_PREVIEW,
      confirmSharingPush: () => ({
        ok: false,
        errors: [{ message: "The origin folder did not answer." }],
        attempt: { attempt_id: "push-9c1d", checkpoint_id: hex("9"), state: "objects_written", detail: "folder unavailable" },
      }),
    })
  );
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  assert.match(m.text("pushAttempt"), /push-9c1d state objects_written · folder unavailable/);
  const retry = m.doc.getElementById("confirmPush") as HTMLButtonElement;
  assert.equal(retry.textContent, "Retry Push");
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  assert.equal(m.fake.count("confirmSharingPush"), 2);
  assert.deepEqual(sent(m.fake.lastCall("confirmSharingPush")), ["confirmSharingPush", GROUP, "push-9c1d"]);
  m.close();
});

// ---- a kept Push attempt stays with its origin ------------------------------------

/** A confirmation the folder leaves unverified: the attempt is kept for a retry. */
function unverified(state = "objects_written") {
  return {
    ok: false,
    errors: [{ message: "The origin folder did not answer." }],
    attempt: { attempt_id: "push-9c1d", checkpoint_id: hex("9"), state, detail: "folder unavailable" },
  };
}

test("a kept Push attempt's retry survives switching away and back", async () => {
  const m = await mount(
    fakeClient({ previewSharingPush: () => PUSH_PREVIEW, confirmSharingPush: () => unverified() })
  );
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  assert.equal(m.doc.getElementById("confirmPush")!.textContent, "Retry Push");
  await m.send({ type: "select_origin", originId: PERSONAL });
  assert.equal(m.doc.getElementById("pushPreview")!.hidden, true, "PERSONAL has no Push of its own");
  await m.send({ type: "select_origin", originId: GROUP });
  assert.equal(m.doc.getElementById("confirmPush")!.textContent, "Retry Push");
  assert.match(m.text("pushAttempt"), /push-9c1d state objects_written/);
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  assert.deepEqual(sent(m.fake.lastCall("confirmSharingPush")), ["confirmSharingPush", GROUP, "push-9c1d"]);
  m.close();
});

test("a Push refused after an arrival was followed keeps its attempt for its origin", async () => {
  const pushing = deferred<unknown>();
  const m = await mount(
    fakeClient({
      sharingOrigins: () => FOCUS_ORIGINS,
      previewSharingPush: () => PUSH_PREVIEW,
      confirmSharingPush: () => pushing.promise,
    })
  );
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  const confirming = m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  await new Promise((resolve) => setImmediate(resolve));
  await m.panel.open({ originId: PERSONAL });
  pushing.resolve(unverified());
  await confirming;
  m.sync();
  assert.equal(postsOfType("state").at(-1)!.selected, PERSONAL);
  assert.equal(m.doc.getElementById("pushPreview")!.hidden, true);
  await m.send({ type: "select_origin", originId: GROUP });
  assert.equal(m.doc.getElementById("confirmPush")!.textContent, "Retry Push");
  m.close();
});

test("while a kept attempt holds the fence, the retry is the one Push offered", async () => {
  const answers = [unverified("objects_written"), { ok: false, errors: [{ message: "Scope moved." }], attempt: { attempt_id: "push-9c1d", checkpoint_id: hex("9"), state: "abandoned", detail: null } }];
  const m = await mount(
    fakeClient({ previewSharingPush: () => PUSH_PREVIEW, confirmSharingPush: () => answers.shift() })
  );
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  assert.equal((m.doc.getElementById("preparePush") as HTMLButtonElement).disabled, true);
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  assert.equal(m.fake.count("previewSharingPush"), 1, "no new attempt while the fence stands");

  // Once the kept attempt is abandoned, a fresh Push can be prepared.
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  assert.equal((m.doc.getElementById("preparePush") as HTMLButtonElement).disabled, false);
  await m.send({ type: "select_origin", originId: PERSONAL });
  await m.send({ type: "select_origin", originId: GROUP });
  assert.equal(m.doc.getElementById("pushPreview")!.hidden, true, "an abandoned attempt is not kept");
  m.close();
});

test("an attempt kept in previewed, refused by another attempt's fence, leaves Push preparable", async () => {
  const m = await mount(
    fakeClient({ previewSharingPush: () => PUSH_PREVIEW, confirmSharingPush: () => unverified("previewed") })
  );
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  assert.equal(m.doc.getElementById("confirmPush")!.textContent, "Retry Push");
  assert.equal((m.doc.getElementById("preparePush") as HTMLButtonElement).disabled, false);
  m.close();
});

test("a Push refused after its origin was detached elsewhere keeps no attempt for a re-attach", async () => {
  const pushing = deferred<unknown>();
  let origins = ORIGINS;
  const m = await mount(
    fakeClient({
      sharingOrigins: () => origins,
      previewSharingPush: () => PUSH_PREVIEW,
      confirmSharingPush: () => pushing.promise,
    })
  );
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  const confirming = m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  await new Promise((resolve) => setImmediate(resolve));
  origins = ORIGINS.filter((origin) => origin.origin_id !== GROUP);
  await m.fire("sharing_origins_changed");
  pushing.resolve(unverified());
  await confirming;
  // Attached again: the detach dropped every attempt of the origin.
  origins = ORIGINS;
  await m.fire("sharing_origins_changed");
  await m.send({ type: "select_origin", originId: GROUP });
  assert.equal(m.doc.getElementById("pushPreview")!.hidden, true);
  assert.equal(postsOfType("state").at(-1)!.pushFenced, false);
  m.close();
});

test("a detached origin's kept attempt goes with it", async () => {
  let origins = ORIGINS;
  const m = await mount(
    fakeClient({
      sharingOrigins: () => origins,
      previewSharingPush: () => PUSH_PREVIEW,
      confirmSharingPush: () => unverified(),
      detachSharingOrigin: () => {
        origins = ORIGINS.filter((origin) => origin.origin_id !== GROUP);
        return { ok: true, origin_id: GROUP, detached: true, warnings: [] };
      },
    })
  );
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  responses.showWarningMessage.push("Detach");
  await m.send({ type: "detach", originId: GROUP });
  origins = ORIGINS;
  await m.fire("sharing_origins_changed");
  await m.send({ type: "select_origin", originId: GROUP });
  assert.equal(m.doc.getElementById("pushPreview")!.hidden, true);
  assert.equal(postsOfType("state").at(-1)!.pushFenced, false);
  m.close();
});

// ---- add share folder, rebind, detach -----------------------------------------

async function shareFolder(t: TestContext): Promise<string> {
  const folder = await mkdtemp(path.join(tmpdir(), "openphysics-share-"));
  t.after(() => rm(folder, { recursive: true, force: true }));
  return folder;
}

test("Add share folder attaches an existing origin without setup", async (t) => {
  const folder = await shareFolder(t);
  const attached: SharingOrigin = { ...ORIGINS[1], origin_id: "origin-new0000000000001", label: "New", available: true };
  await writeFile(path.join(folder, "openphysics-origin.json"), JSON.stringify(attached));
  let origins = ORIGINS;
  const m = await mount(
    fakeClient({
      sharingOrigins: () => origins,
      attachSharingOrigin: () => {
        origins = [...ORIGINS, attached];
        return { ok: true, origin: attached, draft: draftOf(attached.origin_id) };
      },
    })
  );
  responses.showOpenDialog.push([vscode.Uri.file(folder)]);
  const button = m.doc.getElementById("btnAddShareFolder") as HTMLButtonElement;
  assert.equal(button.textContent, "Add share folder…");
  button.click();
  assert.deepEqual(m.posted.at(-1), { type: "add_share_folder" });
  await m.forward();
  assert.deepEqual(m.fake.lastCall("attachSharingOrigin"), ["attachSharingOrigin", folder]);
  assert.equal(recorded.showInputBox.length, 0);
  assert.equal(recorded.showQuickPick.length, 0);
  assert.equal(m.fake.count("createSharingOrigin"), 0);
  assert.equal(m.text("noticeLine"), 'Attached "New".');
  assert.ok(m.row("origins", attached.origin_id)!.querySelector(".op-row")!.classList.contains("sh-selected"));
  m.close();
});

test("an invalid existing origin reports the attach refusal without offering creation", async (t) => {
  const folder = await shareFolder(t);
  const identity = path.join(folder, "openphysics-origin.json");
  await writeFile(identity, "{broken");
  const m = await mount(
    fakeClient({
      attachSharingOrigin: () => ({ ok: false, errors: [{ message: "Malformed origin file." }] }),
    })
  );
  responses.showOpenDialog.push([vscode.Uri.file(folder)]);
  await m.send({ type: "add_share_folder" });
  assert.equal(m.text("errorLine"), "Malformed origin file.");
  assert.equal(recorded.showInputBox.length, 0);
  assert.equal(recorded.showQuickPick.length, 0);
  assert.equal(m.fake.count("createSharingOrigin"), 0);
  m.close();
});

test("Add share folder asks for a label and audience before creating a new origin", async (t) => {
  const folder = await shareFolder(t);
  const created: SharingOrigin = { ...ORIGINS[0], origin_id: "origin-new0000000000002", label: "Shared" };
  const m = await mount(
    fakeClient({
      createSharingOrigin: () => ({ ok: true, origin: created, draft: draftOf(created.origin_id) }),
    })
  );
  responses.showOpenDialog.push([vscode.Uri.file(folder)]);
  responses.showInputBox.push(" Shared ");
  responses.showQuickPick.push("collaborators");
  await m.send({ type: "add_share_folder" });
  assert.deepEqual(m.fake.lastCall("createSharingOrigin"), [
    "createSharingOrigin",
    { folder, label: "Shared", audience: "collaborators" },
  ]);
  assert.equal(recorded.showOpenDialog.length, 1);
  assert.equal(recorded.showInputBox.length, 1);
  assert.equal(recorded.showQuickPick.length, 1);
  assert.equal(m.fake.count("attachSharingOrigin"), 0);
  assert.equal(m.text("noticeLine"), 'Created "Shared".');
  m.close();
});

test("cancelling folder selection or either setup step creates nothing and releases the panel", async (t) => {
  for (const step of ["folder", "label", "empty_label", "audience"]) {
    const folder = await shareFolder(t);
    const m = await mount();
    responses.showOpenDialog.push(step === "folder" ? undefined : [vscode.Uri.file(folder)]);
    responses.showInputBox.push(step === "label" ? undefined : step === "empty_label" ? "   " : "New share");
    responses.showQuickPick.push(undefined);
    await m.send({ type: "add_share_folder" });
    assert.equal(m.fake.count("createSharingOrigin"), 0, step);
    assert.equal(m.fake.count("attachSharingOrigin"), 0, step);
    assert.deepEqual(await readdir(folder), [], step);
    assert.equal(postsOfType("state").at(-1)!.busy, null, step);
    assert.equal((m.doc.getElementById("btnAddShareFolder") as HTMLButtonElement).disabled, false, step);
    assert.equal(recorded.showQuickPick.length, step === "audience" ? 1 : 0, step);
    m.close();
  }
});

test("folder read failures report an error without offering creation", async (t) => {
  const root = await shareFolder(t);
  const file = path.join(root, "file");
  await writeFile(file, "Not a folder");
  for (const folder of [path.join(root, "missing"), file]) {
    const m = await mount();
    responses.showOpenDialog.push([vscode.Uri.file(folder)]);
    await m.send({ type: "add_share_folder" });
    assert.ok(m.text("errorLine"), folder);
    assert.equal(recorded.showInputBox.length, 0);
    assert.equal(recorded.showQuickPick.length, 0);
    assert.equal(m.fake.count("createSharingOrigin"), 0);
    assert.equal(m.fake.count("attachSharingOrigin"), 0);
    m.close();
  }
});

test("a broken origin identity symlink is sent to attach validation without offering creation", async (t) => {
  const folder = await shareFolder(t);
  try {
    await symlink(path.join(folder, "missing"), path.join(folder, "openphysics-origin.json"), "file");
  } catch (error) {
    if (!["EPERM", "EACCES", "ENOTSUP"].includes((error as NodeJS.ErrnoException).code ?? "")) throw error;
    t.skip("This host does not permit creating symlinks.");
    return;
  }
  const m = await mount(fakeClient({
    attachSharingOrigin: () => ({ ok: false, errors: [{ message: "Origin file is unavailable." }] }),
  }));
  responses.showOpenDialog.push([vscode.Uri.file(folder)]);
  await m.send({ type: "add_share_folder" });
  assert.equal(m.fake.count("attachSharingOrigin"), 1);
  assert.equal(m.text("errorLine"), "Origin file is unavailable.");
  assert.equal(recorded.showInputBox.length, 0);
  assert.equal(m.fake.count("createSharingOrigin"), 0);
  m.close();
});

test("Locate folder rebinds the known origin without new-share setup", async () => {
  const origin = { ...ORIGINS[1], available: true };
  const m = await mount(fakeClient({
    rebindSharingOrigin: () => ({ ok: true, origin, draft: draftOf(PERSONAL) }),
  }));
  responses.showOpenDialog.push([vscode.Uri.file("/data/moved")]);
  (m.row("origins", PERSONAL)!.querySelector('[data-act="rebind"]') as HTMLButtonElement).click();
  await m.forward();
  assert.deepEqual(m.fake.lastCall("rebindSharingOrigin"), ["rebindSharingOrigin", PERSONAL, "/data/moved"]);
  assert.equal(recorded.showInputBox.length, 0);
  assert.equal(recorded.showQuickPick.length, 0);
  assert.equal(m.fake.count("createSharingOrigin"), 0);
  m.close();
});

test("detach asks first, and a dismissed prompt detaches nothing", async () => {
  const m = await mount(
    fakeClient({ detachSharingOrigin: () => ({ ok: true, origin_id: GROUP, detached: true, warnings: [] }) })
  );
  (m.row("origins", GROUP)!.querySelector('[data-act="detach"]') as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), { type: "detach", originId: GROUP });
  responses.showWarningMessage.push(undefined);
  await m.forward();
  const [prompt, options, button] = recorded.showWarningMessage.at(-1) as [string, { modal: boolean }, string];
  assert.equal(prompt, 'Detach origin "Group calculations"?');
  assert.equal(options.modal, true);
  assert.equal(button, "Detach");
  assert.equal(m.fake.count("detachSharingOrigin"), 0);
  m.close();
});

test("a detach that dropped a published attempt puts its warning to the user and renders it", async () => {
  const warning =
    "Checkpoint 999999999999 was pushed to this origin and stays in it; this workspace no longer records having pushed it.";
  let origins = ORIGINS;
  const m = await mount(
    fakeClient({
      sharingOrigins: () => origins,
      detachSharingOrigin: () => {
        origins = ORIGINS.filter((origin) => origin.origin_id !== GROUP);
        return { ok: true, origin_id: GROUP, detached: true, warnings: [{ checkpoint_id: hex("9"), message: warning }] };
      },
    })
  );
  responses.showWarningMessage.push("Detach");
  await m.send({ type: "detach", originId: GROUP });
  assert.deepEqual(m.fake.lastCall("detachSharingOrigin"), ["detachSharingOrigin", GROUP]);
  // The confirmation, then the warning, both modal.
  assert.equal(recorded.showWarningMessage.length, 2);
  const [shown, options] = recorded.showWarningMessage.at(-1) as [string, { modal: boolean }];
  assert.equal(shown, warning);
  assert.equal(options.modal, true);
  // Said beside the origins the detach started from, not on the banner.
  assert.deepEqual(
    [...m.doc.querySelectorAll('[data-outcome="origins"] [data-outcome-warnings] li')].map((node) => node.textContent),
    [warning]
  );
  assert.match(m.outcome("origins"), /^Detached "Group calculations"\./);
  assert.equal(m.doc.getElementById("noticeLine")!.hidden, true);
  assert.equal(m.row("origins", GROUP), undefined);
  assert.ok(m.row("origins", PERSONAL)!.querySelector(".op-row")!.classList.contains("sh-selected"));
  m.close();
});

test("a detach with nothing published leaves no warning to confirm", async () => {
  const m = await mount(
    fakeClient({ detachSharingOrigin: () => ({ ok: true, origin_id: GROUP, detached: true, warnings: [] }) })
  );
  responses.showWarningMessage.push("Detach");
  await m.send({ type: "detach", originId: GROUP });
  assert.equal(recorded.showWarningMessage.length, 1, "only the confirmation");
  assert.equal(m.doc.getElementById("warnings")!.hidden, true);
  m.close();
});

// ---- Diff ----------------------------------------------------------------------

test("a Diff against the workspace lists the families that differ, each entry by its name", async () => {
  const diff: SharingDiffResponse = {
    left: "workspace",
    right: SIDE,
    families: {
      node: {
        coverage: "compared",
        added: [{ family: "node", id: "node-cc33", name: "C" }],
        removed: [],
        changed: [{ family: "node", id: "node-aa11", name: "RAYCHAUDHURI", fields: ["content"] }],
      },
      research_file: {
        coverage: "compared",
        added: [{ family: "research_file", anchor: { kind: "project" }, path: "write-up/intro.tex", name: "write-up/intro.tex" }],
        removed: [],
        changed: [
          { family: "research_file", anchor: { kind: "working_dir", target: "target-77ab", revision: 2, dir: "code" }, path: "solver.py", name: "solver.py in code of Horizon" },
          { family: "research_file", anchor: { kind: "working_dir", target: "target-88cd", revision: 1, dir: "code" }, path: "solver.py", name: "solver.py in code of Bounds" },
        ],
      },
      goal: { coverage: "compared", added: [], removed: [], changed: [] },
      user_note_file: { coverage: "omitted_right", added: [], removed: [], changed: [] },
    },
    database_modified: false,
    database_warning: null,
  };
  const m = await mount(fakeClient({ sharingDiff: () => diff }));
  await selectCheckpoint(m, C_COMPLETE);
  m.doc.querySelector<HTMLButtonElement>('[data-home-act="diff"]')!.click();
  assert.deepEqual(m.posted.at(-1), {type: "diff", left: "workspace", right: C_COMPLETE});
  await m.forward();
  assert.deepEqual(sent(m.fake.lastCall("sharingDiff")), ["sharingDiff", "workspace", SIDE]);
  const rows = m.doc.querySelectorAll(".sh-diff-list section");
  assert.deepEqual([...rows].map(node => node.getAttribute("data-family")), ["node", "research_file", "user_note_file"]);
  const unit = m.doc.querySelector<HTMLButtonElement>('.sh-diff-unit[data-id="node-aa11"]')!;
  assert.match(unit.textContent!, /RAYCHAUDHURIStatement/);
  assert.equal(unit.title, "node-aa11");
  assert.match(rows[2].textContent!, /Outside B’s scope/);
  assert.equal(m.doc.querySelector<HTMLElement>("#diffZone [data-database-modified]")!.hidden, true);
  const file = [...rows[1].querySelectorAll("button")].find(button => button.textContent?.includes("solver.py in code of Horizon"))!;
  file.click();
  await m.forward();
  const native = '[{"dir":"code","kind":"working_dir","revision":2,"target":"target-77ab"},"solver.py"]';
  assert.deepEqual(m.fake.lastCall("sharingUnit")?.slice(1), [GROUP, C_COMPLETE, "research_file", native]);
  assert.deepEqual(m.fake.lastCall("sharingWorkspaceUnit")?.slice(1), ["research_file", native]);
  assert.ok(m.doc.querySelector("#diffZone [data-side]"), "the selected unit's comparison is drawn inline");
  m.doc.getElementById("closeDiff")!.click();
  await m.forward();
  assert.equal(m.doc.activeElement?.getAttribute("data-home-act"), "diff");
  m.close();
});

test("a Diff of a checkpoint whose database was changed carries the daemon's warning", async () => {
  const diff: SharingDiffResponse = {
    left: "workspace",
    right: SIDE,
    families: {},
    database_modified: true,
    database_warning: MODIFIED_WARNING,
  };
  const m = await mount(fakeClient({ sharingDiff: () => diff }));
  await m.send({ type: "diff", checkpoint: C_COMPLETE });
  assert.equal(m.doc.querySelector("#diffZone [data-database-modified]")!.textContent, MODIFIED_WARNING);
  m.close();
});

test("a checkpoint comparison opens native records on both sides and can reverse A and B", async () => {
  const left = GROUP + ":" + C_BASE;
  const right = GROUP + ":" + C_COMPLETE;
  const fake = fakeClient({
    sharingCheckpoints: () => ({origin_id: GROUP, checkpoints: [
      ...CHECKPOINTS, {...CHECKPOINTS[0], checkpoint_id: C_BASE, note: NO_NOTE},
    ]}),
    sharingDiff: (a: string, b: string) => ({
      left: a, right: b, families: {
        literature_entry: {coverage: "compared", added: [], removed: [], changed: [{
          family: "literature_entry", id: "aligned", name: "Shared paper", fields: ["title"],
          left_unit: {family: "restricted_literature_entry", id: "paper-a"},
          right_unit: {family: "literature_entry", id: "paper-b"},
        }]},
      }, database_modified: false, database_warning: null,
    }),
  });
  const m = await mount(fake);
  await m.send({type: "diff", left: C_BASE, right: C_COMPLETE});
  m.doc.querySelector<HTMLButtonElement>(".sh-diff-unit")!.click();
  await m.forward();
  const units = fake.calls.filter(([name]) => name === "sharingUnit").map(call => call.slice(1));
  assert.deepEqual(units, [[GROUP, C_BASE, "restricted_literature_entry", "paper-a"], [GROUP, C_COMPLETE, "literature_entry", "paper-b"]]);
  assert.equal(fake.count("sharingWorkspaceUnit"), 0);
  assert.equal(m.doc.querySelectorAll("#diffZone [data-side]").length > 1, true);
  m.doc.querySelector<HTMLButtonElement>("[data-swap]")!.click();
  assert.deepEqual(m.posted.at(-1), {type: "diff", left: right, right: left});
  await m.forward();
  assert.deepEqual(sent(fake.lastCall("sharingDiff")), ["sharingDiff", right, left]);
  m.close();
});

test("a workspace event refreshes the selected Diff entry and clears obsolete evidence", async () => {
  let source = "first reading";
  const fake = fakeClient({
    sharingDiff: (left: string, right: string) => ({left, right, families: {node: {coverage: "compared",
      changed: [{family: "node", id: "n", fields: ["content"]}], added: [], removed: []}}, database_modified: false, database_warning: null}),
    sharingWorkspaceUnit: () => ({family: "node", id: "n", shape: "unit", content: {content: source}}),
  });
  const m = await mount(fake);
  await m.send({type: "diff", left: "workspace", right: C_COMPLETE});
  m.doc.querySelector<HTMLButtonElement>(".sh-diff-unit")!.click();
  await m.forward();
  assert.match(m.text("diffZone"), /first reading/);
  source = "second reading";
  await m.fire("nodes_changed");
  assert.match(m.text("diffZone"), /second reading/);
  assert.doesNotMatch(m.text("diffZone"), /first reading/);
  m.close();
});

test("a late unit read cannot replace the next selected Diff entry", async () => {
  const delayed = deferred<any>();
  const fake = fakeClient({
    sharingDiff: (left: string, right: string) => ({left, right, families: {node: {coverage: "compared",
      added: [{family: "node", id: "added"}], removed: [{family: "node", id: "removed"}], changed: []}},
      database_modified: false, database_warning: null}),
    sharingUnit: () => delayed.promise,
    sharingWorkspaceUnit: () => ({family: "node", id: "removed", shape: "unit", content: {content: "workspace-only unit"}}),
  });
  const m = await mount(fake);
  await m.send({type: "diff", left: "workspace", right: C_COMPLETE});
  const inspect = (id: string, state: string) => m.send({type: "inspect_diff_entry", left: "workspace", right: SIDE, family: "node", id, state});
  const earlier = inspect("added", "added");
  await new Promise(resolve => setImmediate(resolve));
  await inspect("removed", "removed");
  delayed.resolve({family: "node", id: "added", shape: "unit", content: {content: "older result"}});
  await earlier;
  assert.match(m.text("diffZone"), /workspace-only unit/);
  assert.doesNotMatch(m.text("diffZone"), /older result/);
  assert.equal(fake.count("sharingUnit"), 1, "only B holds the addition");
  assert.equal(fake.count("sharingWorkspaceUnit"), 1, "only A holds the removal");
  m.close();
});

test("overlapping refreshes retain a non-first selected entry in the same Diff", async () => {
  const pending = deferred<SharingDiffResponse>();
  const result: SharingDiffResponse = {left: "workspace", right: SIDE, database_modified: false, database_warning: null,
    families: {node: {coverage: "compared", changed: [], removed: [], added: [
      {family: "node", id: "first"}, {family: "node", id: "selected"},
    ]}}};
  let requests = 0;
  const m = await mount(fakeClient({sharingDiff: () => ++requests === 2 ? pending.promise : result}));
  await m.send({type: "diff", left: "workspace", right: C_COMPLETE});
  await m.send({type: "inspect_diff_entry", left: "workspace", right: SIDE, family: "node", id: "selected", state: "added"});
  const earlier = m.fire("nodes_changed");
  await new Promise(resolve => setImmediate(resolve));
  await m.fire("changes_changed");
  pending.resolve(result);
  await earlier;
  assert.equal(m.doc.querySelector('.sh-diff-unit[aria-pressed="true"]')?.getAttribute("data-id"), "selected");
  m.close();
});

test("an older history listing cannot replace a newer generation of the same origin", async () => {
  const delayed = deferred<{origin_id: string; checkpoints: SharingCheckpointRow[]}>();
  let reads = 0;
  const m = await mount(fakeClient({sharingCheckpoints: () => {
    if (++reads === 2) return delayed.promise;
    return {origin_id: GROUP, checkpoints: reads === 1 ? CHECKPOINTS : CHECKPOINTS.filter(row => row.checkpoint_id !== C_INVALID)};
  }}));
  const earlier = m.fire("sharing_checkpoints_changed");
  await new Promise(resolve => setImmediate(resolve));
  await m.fire("sharing_checkpoints_changed");
  delayed.resolve({origin_id: GROUP, checkpoints: CHECKPOINTS});
  await earlier;
  assert.equal(m.row("checkpoints", C_INVALID), undefined);
  m.close();
});

test("arrival badges follow the current origin's inbox even after dismissal", async () => {
  let dismissed = false;
  const fake = fakeClient({attention: () => ({items: dismissed ? [] : [
    {type: "sharing_arrival", deep_link: {origin_id: GROUP}, meta: {checkpoints: [{checkpoint_id: C_COMPLETE}]}},
    {type: "sharing_arrival", deep_link: {origin_id: PERSONAL}, meta: {checkpoints: [{checkpoint_id: C_ARRIVING}]}},
  ]})});
  const m = await mount(fake);
  assert.match(m.row("checkpoints", C_COMPLETE)!.textContent!, /New/);
  assert.doesNotMatch(m.row("checkpoints", C_ARRIVING)!.textContent!, /New/);
  dismissed = true;
  await m.fire("attention_changed");
  assert.doesNotMatch(m.row("checkpoints", C_COMPLETE)!.textContent!, /New/);
  m.close();
});

// ---- SSE: each event refreshes the part it names ------------------------------

test("the panel listens for sharing, arrival and workspace comparison changes", async () => {
  const m = await mount();
  assert.deepEqual(m.subscribed(), [
    "attention_changed", "briefs_changed", "changes_changed", "cluster_graph_changed", "guidance_changed",
    "hello", "layout_changed", "nodes_changed", "settings_changed", "sharing_checkpoints_changed",
    "sharing_draft_changed", "sharing_origins_changed", "state_changed", "targets_changed",
  ]);
  m.close();
});

test("each sharing event refetches the part it names and no other", async () => {
  const m = await mount();
  const counts = () => ({
    origins: m.fake.count("sharingOrigins"),
    checkpoints: m.fake.count("sharingCheckpoints"),
    draft: m.fake.count("sharingDraft"),
  });
  const before = counts();

  await m.fire("sharing_checkpoints_changed");
  assert.deepEqual(counts(), { ...before, checkpoints: before.checkpoints + 1 });
  assert.deepEqual(m.fake.lastCall("sharingCheckpoints"), ["sharingCheckpoints", GROUP]);

  await m.fire("sharing_draft_changed");
  assert.deepEqual(counts(), { ...before, checkpoints: before.checkpoints + 1, draft: before.draft + 1 });
  assert.deepEqual(m.fake.lastCall("sharingDraft"), ["sharingDraft", GROUP]);

  await m.fire("sharing_origins_changed");
  assert.deepEqual(counts(), {
    origins: before.origins + 1,
    checkpoints: before.checkpoints + 1,
    draft: before.draft + 1,
  });
  m.close();
});

test("a checkpoints event renders the arrival state that advanced", async () => {
  let rows = CHECKPOINTS;
  const m = await mount(fakeClient({sharingCheckpoints: originId => ({origin_id: originId, checkpoints: rows})}));
  rows = CHECKPOINTS.map(row => row.checkpoint_id === C_ARRIVING ? {...row, arrival: "complete", detail: null} : row);
  await m.fire("sharing_checkpoints_changed");
  await selectCheckpoint(m, C_ARRIVING);
  assert.ok(m.doc.querySelector('[data-home-act="pull"]'));
  m.close();
});

test("a draft event renders the draft as it now stands", async () => {
  let draft = draftOf(GROUP);
  const m = await mount(fakeClient({ sharingDraft: () => draft }));
  draft = draftOf(GROUP, { pending_sources: [] });
  await m.fire("sharing_draft_changed");
  assert.equal(m.doc.querySelectorAll("#pendingSources > [data-key]:not([data-leaving])").length, 0);
  assert.equal(m.doc.getElementById("pendingEmpty")!.hidden, false);
  m.close();
});

test("an origins event whose origin's folder came back refetches its history as well", async () => {
  let origins = ORIGINS.map((origin) => (origin.origin_id === GROUP ? { ...origin, available: false } : origin));
  const m = await mount(fakeClient({ sharingOrigins: () => origins }));
  const listed = m.fake.count("sharingCheckpoints");
  origins = ORIGINS;
  await m.fire("sharing_origins_changed");
  assert.equal(m.fake.count("sharingCheckpoints"), listed + 1);
  assert.ok(m.row("origins", GROUP)!.querySelector(".op-row-status.ok"));
  m.close();
});

test("an origins event for an origin detached elsewhere moves the view to the next origin", async () => {
  let origins = ORIGINS;
  const m = await mount(fakeClient({ sharingOrigins: () => origins }));
  await m.send({ type: "pull_preview", checkpoint: C_COMPLETE });
  assert.equal(m.doc.getElementById("previewZone")!.hidden, false);
  origins = ORIGINS.filter((origin) => origin.origin_id !== GROUP);
  await m.fire("sharing_origins_changed");
  assert.equal(m.row("origins", GROUP), undefined);
  assert.deepEqual(m.fake.lastCall("sharingDraft"), ["sharingDraft", PERSONAL]);
  assert.equal(m.doc.getElementById("previewZone")!.hidden, true, "the detached origin's preview goes with it");
  m.close();
});

test("a preview that answers after its origin left the view is not shown under the next one", async () => {
  let release: (answer: unknown) => void = () => undefined;
  let origins = ORIGINS;
  const m = await mount(
    fakeClient({
      sharingOrigins: () => origins,
      previewSharingPull: () => new Promise((resolve) => (release = resolve)),
    })
  );
  const pending = m.send({ type: "pull_preview", checkpoint: C_COMPLETE });
  await new Promise((resolve) => setImmediate(resolve));
  origins = ORIGINS.filter((origin) => origin.origin_id !== GROUP);
  await m.fire("sharing_origins_changed");
  release({ ok: true, ...pullPreview() });
  await pending;
  const state = postsOfType("state").at(-1)!;
  assert.equal(state.selected, PERSONAL);
  assert.equal(state.preview, null);
  assert.equal(state.busy, null);
  m.close();
});

// ---- a focus asked for while an operation runs waits for it --------------------

/** Two origins, both with folders, one with a scope ceiling of its own. */
const FOCUS_ORIGINS: SharingOrigin[] = [ORIGINS[0], { ...ORIGINS[1], available: true }];

function deferred<T>(): { promise: Promise<T>; resolve(value: T): void; reject(error: Error): void } {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}

test("an arrival opened while a Push confirms waits, and the Push answers onto its own origin", async () => {
  const pushing = deferred<unknown>();
  const m = await mount(
    fakeClient({
      sharingOrigins: () => FOCUS_ORIGINS,
      previewSharingPush: () => PUSH_PREVIEW,
      confirmSharingPush: () => pushing.promise,
    })
  );
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  const confirming = m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  await new Promise((resolve) => setImmediate(resolve));

  await m.panel.open({ originId: PERSONAL, checkpoints: [hex("b")] });
  assert.equal(postsOfType("state").at(-1)!.selected, GROUP, "the switch waits for the Push");

  pushing.resolve({
    ok: true,
    attempt_id: "push-9c1d",
    origin_id: GROUP,
    checkpoint_id: hex("9"),
    state: "recorded",
    folder: "/home/alice/Dropbox/group",
    transport: null,
    draft: draftOf(GROUP),
  });
  await confirming;
  const state = postsOfType("state").at(-1)!;
  assert.equal(state.selected, PERSONAL);
  assert.deepEqual(state.highlight, [hex("b")]);
  assert.equal(state.pushed, null, "GROUP's Push is not shown in PERSONAL's Push zone");
  assert.equal(state.pushPreview, null);
  assert.equal((state.draft as SharingDraft).origin_id, PERSONAL);
  assert.deepEqual(state.outcomes, {}, "GROUP's Push outcome went with GROUP's Push zone");
  assert.equal(m.outcome("push"), "");
  assert.deepEqual(m.fake.lastCall("sharingDraft"), ["sharingDraft", PERSONAL]);
  m.close();
});

test("an arrival opened while an apply runs waits, and a refreshed preview is not shown under the other origin", async () => {
  const applying = deferred<SharingApplyResponse>();
  const m = await mount(
    fakeClient({ sharingOrigins: () => FOCUS_ORIGINS, applySharingPull: () => applying.promise })
  );
  await preparePull(m);
  await answerKeepBoth(m);
  const running = m.send({ type: "apply" });
  await new Promise((resolve) => setImmediate(resolve));
  await m.panel.open({ originId: PERSONAL });
  applying.resolve({
    ok: false,
    errors: [{ message: "moved" }],
    preview: pullPreview({ preview_id: "prev-refreshed" }),
  });
  await running;
  const state = postsOfType("state").at(-1)!;
  assert.equal(state.selected, PERSONAL);
  assert.equal(state.preview, null);
  assert.deepEqual(state.answers, {});
  assert.deepEqual(state.outcomes, {}, "the refusal named GROUP's preview, which went with GROUP");
  m.close();
});

test("an arrival opened while a scope write runs waits, and the draft shown is the new origin's", async () => {
  const selecting = deferred<unknown>();
  const m = await mount(
    fakeClient({ sharingOrigins: () => FOCUS_ORIGINS, selectSharingScope: () => selecting.promise })
  );
  const writing = m.send({ type: "set_scope", scope: [] });
  await new Promise((resolve) => setImmediate(resolve));
  await m.panel.open({ originId: PERSONAL });
  selecting.resolve({ ok: true, draft: draftOf(GROUP, { scope: [] }) });
  await writing;
  const state = postsOfType("state").at(-1)!;
  assert.equal(state.selected, PERSONAL);
  assert.equal((state.draft as SharingDraft).origin_id, PERSONAL);
  m.close();
});

test("the last focus asked for while an operation runs is the one taken", async () => {
  const selecting = deferred<unknown>();
  const m = await mount(
    fakeClient({ sharingOrigins: () => FOCUS_ORIGINS, selectSharingScope: () => selecting.promise })
  );
  const writing = m.send({ type: "set_scope", scope: [] });
  await new Promise((resolve) => setImmediate(resolve));
  await m.panel.open({ originId: PERSONAL });
  await m.panel.open({ originId: GROUP, checkpoints: [C_ARRIVING] });
  selecting.resolve({ ok: true, draft: draftOf(GROUP, { scope: [] }) });
  await writing;
  const state = postsOfType("state").at(-1)!;
  assert.equal(state.selected, GROUP);
  assert.deepEqual(state.highlight, [C_ARRIVING]);
  m.close();
});

test("a refreshed preview answering after its origin was detached elsewhere is not shown under the next one", async () => {
  const applying = deferred<SharingApplyResponse>();
  let origins = ORIGINS;
  const m = await mount(
    fakeClient({ sharingOrigins: () => origins, applySharingPull: () => applying.promise })
  );
  await preparePull(m);
  await answerKeepBoth(m);
  const running = m.send({ type: "apply" });
  await new Promise((resolve) => setImmediate(resolve));
  origins = ORIGINS.filter((origin) => origin.origin_id !== GROUP);
  await m.fire("sharing_origins_changed");
  applying.resolve({ ok: false, errors: [{ message: "moved" }], preview: pullPreview({ preview_id: "prev-late" }) });
  await running;
  const state = postsOfType("state").at(-1)!;
  assert.equal(state.selected, PERSONAL);
  assert.equal(state.preview, null);
  m.close();
});

test("a Push answering after its origin was detached elsewhere is not shown under the next one", async () => {
  const pushing = deferred<unknown>();
  let origins = ORIGINS;
  const m = await mount(
    fakeClient({
      sharingOrigins: () => origins,
      previewSharingPush: () => PUSH_PREVIEW,
      confirmSharingPush: () => pushing.promise,
    })
  );
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  const confirming = m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  await new Promise((resolve) => setImmediate(resolve));
  origins = ORIGINS.filter((origin) => origin.origin_id !== GROUP);
  await m.fire("sharing_origins_changed");
  pushing.resolve({
    ok: false,
    errors: [{ message: "The origin folder did not answer." }],
    attempt: { attempt_id: "push-9c1d", checkpoint_id: hex("9"), state: "objects_written", detail: null },
  });
  await confirming;
  const state = postsOfType("state").at(-1)!;
  assert.equal(state.selected, PERSONAL);
  assert.equal(state.pushAttempt, null);
  assert.equal(state.pushPreview, null);
  m.close();
});

test("a checkpoint listing answering after its origin left the view is not shown under the next one", async () => {
  const listing = deferred<unknown>();
  let slow = false;
  const m = await mount(
    fakeClient({
      sharingCheckpoints: (originId: string) =>
        originId === GROUP && slow
          ? listing.promise
          : { origin_id: originId, checkpoints: originId === GROUP ? CHECKPOINTS : [] },
    })
  );
  slow = true;
  const refetch = m.fire("sharing_checkpoints_changed");
  await new Promise((resolve) => setImmediate(resolve));
  await m.send({ type: "select_origin", originId: PERSONAL });
  listing.resolve({ origin_id: GROUP, checkpoints: CHECKPOINTS });
  await refetch;
  const state = postsOfType("state").at(-1)!;
  assert.equal(state.selected, PERSONAL);
  assert.deepEqual(state.checkpoints, []);
  m.close();
});

// ---- rows open from the keyboard; a failed read is read again --------------------

test("a checkpoint row opens from the keyboard and keeps the focus", async () => {
  const m = await mount();
  const row = m.row("checkpoints", C_COMPLETE)!;
  assert.equal(row.tagName, "BUTTON");
  row.focus();
  row.dispatchEvent(new m.doc.defaultView!.KeyboardEvent("keydown", {key: "ArrowDown", bubbles: true}));
  assert.equal((m.doc.activeElement as HTMLElement).classList.contains("sh-home-row"), true);
  assert.equal(m.doc.activeElement!.getAttribute("aria-pressed"), "true");
  m.close();
});

test("a pending source opens from the keyboard", async () => {
  const m = await mount();
  const head = m.row("pendingSources", "psrc-5e1f0c9a2b7d4e36")!.querySelector('[data-act="expand"]') as HTMLElement;
  head.dispatchEvent(new m.doc.defaultView!.KeyboardEvent("keydown", { key: " ", bubbles: true }));
  assert.ok(m.row("pendingSources", "psrc-5e1f0c9a2b7d4e36")!.querySelector(".op-row")!.classList.contains("expanded"));
  m.close();
});

test("a provenance read that failed is read again on the next expand", async () => {
  let fail = true;
  const m = await mount(
    fakeClient({
      sharingCheckpoint: (originId: string, checkpointId: string) => {
        if (fail) {
          throw new Error("the folder did not answer");
        }
        return { ...CHECKPOINTS[0], origin_id: originId, checkpoint_id: checkpointId, manifest: PUSH_PREVIEW.manifest };
      },
    })
  );
  await m.send({ type: "inspect", checkpoint: C_COMPLETE });
  assert.deepEqual(
    (postsOfType("state").at(-1)!.provenance as Record<string, unknown>)[C_COMPLETE],
    { error: "the folder did not answer" }
  );
  fail = false;
  await m.send({ type: "inspect", checkpoint: C_COMPLETE });
  assert.equal(m.fake.count("sharingCheckpoint"), 2);
  assert.equal(
    ((postsOfType("state").at(-1)!.provenance as Record<string, unknown[]>)[C_COMPLETE]).length,
    2
  );
  await m.send({ type: "inspect", checkpoint: C_COMPLETE });
  assert.equal(m.fake.count("sharingCheckpoint"), 2, "a read that succeeded is not read again");
  m.close();
});

// ---- notes -------------------------------------------------------------------

function withNote(over: Partial<SharingCheckpointNote>): SharingCheckpointNote {
  return { ...CHECKPOINTS[0].note, ...over };
}

/** A client whose GROUP history is `rows`. */
function historyOf(rows: SharingCheckpointRow[], over: Record<string, (...args: any[]) => unknown> = {}) {
  return fakeClient({
    sharingCheckpoints: (originId: string) => ({ origin_id: originId, checkpoints: originId === GROUP ? rows : [] }),
    ...over,
  });
}

async function openNote(m: Mounted, checkpoint: string): Promise<void> {
  await selectCheckpoint(m, checkpoint);
  (m.doc.querySelector('[data-home-act="note"]') as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), { type: "edit_note", checkpoint });
  await m.forward();
}

function field(m: Mounted, id: string): HTMLInputElement {
  return m.doc.getElementById(id) as HTMLInputElement;
}

test("a checkpoint shows its label and message, a field changed after the Push marked with who changed it", async () => {
  const m = await mount();
  await selectCheckpoint(m, C_COMPLETE);
  assert.match(m.text("sharingHome"), /Two-loop check/);
  assert.match(m.text("sharingHome"), /Agrees with the literature to four digits/);
  assert.match(m.text("sharingHome"), /Message set by Grace/);
  await selectCheckpoint(m, C_INVALID);
  assert.match(m.text("sharingHome"), /Torn\?/);
  m.close();
});

test("a field cleared after the Push says who cleared it", async () => {
  const rows = [
    { ...CHECKPOINTS[0], note: withNote({ label: "", label_changed_at: "2026-09-28T09:00:00Z", label_changed_by: "Bob" }) },
  ];
  const m = await mount(historyOf(rows));
  await selectCheckpoint(m, C_COMPLETE);
  assert.match(m.text("sharingHome"), /Title cleared by Bob/);
  m.close();
});

test("the note editor opens on the checkpoint's note under the remembered name, and sends only what changed", async () => {
  const saved = withNote({ message: "Revised.", message_changed_at: "2026-09-28T10:00:00Z", message_changed_by: "Ada" });
  const m = await mount(
    fakeClient({
      previewSharingPush: () => PUSH_PREVIEW,
      setSharingNote: () => ({ ok: true, origin_id: GROUP, checkpoint_id: C_COMPLETE, note: saved }),
    })
  );
  // The name the Push dialog last carried is the one remembered.
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  assert.equal(m.doc.getElementById("noteZone")!.hidden, true);

  await openNote(m, C_COMPLETE);
  assert.equal(m.doc.getElementById("noteZone")!.hidden, false);
  assert.equal(m.text("noteTitle"), "Note of Two-loop check (222222222222)");
  assert.equal(field(m, "noteLabel").value, "Two-loop check");
  assert.equal(field(m, "noteMessage").value, "Agrees with the literature\nto four digits.");
  assert.equal(field(m, "noteName").value, "Ada");

  field(m, "noteMessage").value = "  Revised.  ";
  (m.doc.getElementById("saveNote") as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), {
    type: "save_note",
    checkpoint: C_COMPLETE,
    collaboratorName: "Ada",
    label: "Two-loop check",
    message: "  Revised.  ",
  });
  await m.forward();

  assert.deepEqual(m.fake.lastCall("setSharingNote"), ["setSharingNote", GROUP, C_COMPLETE, "Ada", { message: "Revised." }]);
  assert.equal(m.doc.getElementById("noteZone")!.hidden, true);
  assert.match(m.text("sharingHome"), /Revised\./);
  assert.match(m.text("sharingHome"), /Message set by Ada/);
  m.close();
});

test("an emptied field is sent empty to clear it, and an edit that changes nothing sends nothing", async () => {
  const m = await mount(
    fakeClient({
      setSharingNote: (_o: string, checkpoint: string) => ({ ok: true, origin_id: GROUP, checkpoint_id: checkpoint, note: NO_NOTE }),
    })
  );
  await openNote(m, C_COMPLETE);
  field(m, "noteName").value = "Bob";
  field(m, "noteLabel").value = "   ";
  await m.send({
    type: "save_note",
    checkpoint: C_COMPLETE,
    collaboratorName: "Bob",
    label: field(m, "noteLabel").value,
    message: field(m, "noteMessage").value,
  });
  assert.deepEqual(m.fake.lastCall("setSharingNote"), ["setSharingNote", GROUP, C_COMPLETE, "Bob", { label: "" }]);

  await openNote(m, C_ARRIVING);
  await m.send({ type: "save_note", checkpoint: C_ARRIVING, collaboratorName: "Bob", label: " ", message: "" });
  assert.equal(m.fake.count("setSharingNote"), 1, "nothing changed, nothing sent");
  assert.equal(m.doc.getElementById("noteZone")!.hidden, true);
  m.close();
});

test("a refused note edit keeps the editor open and shows the refusal", async () => {
  const m = await mount(
    fakeClient({
      setSharingNote: () => ({ ok: false, errors: [{ message: "The folder bound to this origin does not hold it." }] }),
    })
  );
  await openNote(m, C_COMPLETE);
  field(m, "noteLabel").value = "Renamed";
  await m.send({ type: "save_note", checkpoint: C_COMPLETE, collaboratorName: "Ada", label: "Renamed", message: field(m, "noteMessage").value });
  assert.equal(m.outcome("note"), "The folder bound to this origin does not hold it.");
  assert.equal(m.doc.getElementById("noteZone")!.hidden, false);
  assert.equal(field(m, "noteLabel").value, "Renamed", "what was typed is kept for a retry");
  assert.match(m.text("sharingHome"), /Two-loop check/);
  m.close();
});

test("Save waits on a collaborator name, and the name given is remembered for the Push dialog", async () => {
  const m = await mount(
    fakeClient({
      setSharingNote: () => ({ ok: true, origin_id: GROUP, checkpoint_id: C_COMPLETE, note: withNote({ label: "L" }) }),
    })
  );
  await openNote(m, C_COMPLETE);
  const save = m.doc.getElementById("saveNote") as HTMLButtonElement;
  assert.equal(field(m, "noteName").value, "");
  assert.equal(save.disabled, true);
  field(m, "noteName").value = "Grace";
  field(m, "noteName").dispatchEvent(new m.doc.defaultView!.Event("input"));
  assert.equal(save.disabled, false);
  field(m, "noteLabel").value = "L";
  save.click();
  await m.forward();
  assert.deepEqual(m.fake.lastCall("setSharingNote"), ["setSharingNote", GROUP, C_COMPLETE, "Grace", { label: "L" }]);
  assert.equal(postsOfType("state").at(-1)!.collaboratorName, "Grace");
  assert.equal(field(m, "collaboratorName").value, "Grace");
  m.close();
});

test("what is typed in the note editor survives a refresh of the history", async () => {
  const m = await mount();
  await openNote(m, C_COMPLETE);
  field(m, "noteLabel").value = "Half-typed";
  await m.fire("sharing_checkpoints_changed");
  assert.equal(field(m, "noteLabel").value, "Half-typed");
  assert.equal(m.doc.getElementById("noteZone")!.hidden, false);
  await m.send({ type: "cancel_note" });
  assert.equal(m.doc.getElementById("noteZone")!.hidden, true);
  m.close();
});

test("the Push dialog carries a label and a message into the preview, and starts empty after the Push", async () => {
  const m = await mount(
    fakeClient({
      previewSharingPush: () => PUSH_PREVIEW,
      confirmSharingPush: () => ({
        ok: true,
        attempt_id: "push-9c1d",
        origin_id: GROUP,
        checkpoint_id: hex("9"),
        state: "recorded",
        folder: "/home/alice/Dropbox/group",
        transport: null,
        draft: draftOf(GROUP),
      }),
    })
  );
  field(m, "collaboratorName").value = "Ada";
  field(m, "pushLabel").value = " Two-loop ";
  field(m, "pushMessage").value = "Agrees.\n";
  (m.doc.getElementById("preparePush") as HTMLButtonElement).click();
  assert.deepEqual(m.posted.at(-1), {
    type: "push_preview",
    collaboratorName: "Ada",
    label: " Two-loop ",
    message: "Agrees.\n",
  });
  await m.forward();
  assert.deepEqual(sent(m.fake.lastCall("previewSharingPush")), [
    "previewSharingPush",
    GROUP,
    "Ada",
    undefined,
    { label: "Two-loop", message: "Agrees." },
  ]);
  assert.equal(m.doc.querySelector('#pushPreview [data-push-note="label"]')!.textContent, "Two-loop");
  assert.equal(m.doc.querySelector('#pushPreview [data-push-note="message"]')!.textContent, "Agrees.");

  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  assert.equal(field(m, "pushLabel").value, "");
  assert.equal(field(m, "pushMessage").value, "");
  m.close();
});

test("a kept Push attempt keeps the label and message its preview carried", async () => {
  const m = await mount(
    fakeClient({ previewSharingPush: () => PUSH_PREVIEW, confirmSharingPush: () => unverified() })
  );
  await m.send({ type: "push_preview", collaboratorName: "Ada", label: "Two-loop", message: "" });
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  await m.send({ type: "select_origin", originId: PERSONAL });
  assert.equal(m.doc.querySelector('#pushPreview [data-push-note="label"]'), null);
  await m.send({ type: "select_origin", originId: GROUP });
  assert.equal(m.doc.getElementById("confirmPush")!.textContent, "Retry Push");
  assert.equal(m.doc.querySelector('#pushPreview [data-push-note="label"]')!.textContent, "Two-loop");
  assert.equal(m.doc.querySelector('#pushPreview [data-push-note="message"]'), null);
  m.close();
});

// ---- opening on an arrival ---------------------------------------------------

test("opening on an arrival item's origin selects it and marks the checkpoints it listed", async () => {
  const arrivals: SharingCheckpointRow[] = [
    { ...CHECKPOINTS[0], checkpoint_id: hex("a"), collaborator_name: "Grace" },
    { ...CHECKPOINTS[0], checkpoint_id: hex("b"), collaborator_name: "Grace" },
  ];
  const m = await mount(
    fakeClient({
      sharingCheckpoints: (originId: string) => ({
        origin_id: originId,
        checkpoints: originId === PERSONAL ? arrivals : CHECKPOINTS,
      }),
    }),
    { originId: PERSONAL, checkpoints: [hex("b")] }
  );
  assert.ok(m.row("origins", PERSONAL)!.querySelector(".op-row")!.classList.contains("sh-selected"));
  assert.deepEqual(m.fake.lastCall("sharingCheckpoints"), ["sharingCheckpoints", PERSONAL]);
  assert.equal(m.fake.count("sharingCheckpoints"), 1, "the first origin's history is never read");
  assert.equal(m.row("checkpoints", hex("b"))!.getAttribute("aria-pressed"), "true");

  // A second arrival on an open panel moves it to that item's origin.
  await m.panel.open({ originId: GROUP, checkpoints: [C_COMPLETE] });
  m.sync();
  assert.ok(m.row("origins", GROUP)!.querySelector(".op-row")!.classList.contains("sh-selected"));
  assert.equal(m.row("checkpoints", C_COMPLETE)!.getAttribute("aria-pressed"), "true");
  m.close();
});

test("the panel says so when the engine is not connected", async () => {
  resetVscodeMock();
  const events = capturingRegistry();
  const panel = new SharingPanel(
    {
      context: { extensionUri: vscode.Uri.file("/ext"), workspaceState: makeMemento() } as unknown as vscode.ExtensionContext,
      clientProvider: async () => undefined,
      appendLine: () => undefined,
    },
    events.registry
  );
  await panel.open();
  recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  const state = postsOfType("state").at(-1)!;
  assert.equal((state.loadErrors as { origins: string }).origins, "The OpenPhysics engine is not connected.");
});

// ---- progress: the working line names the panel's own request's stage ----------------

const POLL_MS = 5;

async function poll(t: TestContext, count: number): Promise<void> {
  const turn = () => new Promise((resolve) => setImmediate(resolve));
  await turn();
  for (let n = 0; n < count; n++) {
    t.mock.timers.tick(POLL_MS);
    // Let the read settle and the loop arm its next timer.
    await turn();
  }
}

const PUSHED = {
  ok: true,
  attempt_id: "push-9c1d",
  origin_id: GROUP,
  checkpoint_id: hex("9"),
  state: "recorded",
  folder: "/home/alice/Dropbox/group",
  transport: null,
  draft: draftOf(GROUP),
};

test("the working line names the stage of the panel's own request within two polls", async (t) => {
  const pushing = deferred<unknown>();
  let snapshot: (requestId: string) => SharingProgress = () => ({ active: false });
  const fake = fakeClient({
    previewSharingPush: () => PUSH_PREVIEW,
    confirmSharingPush: () => pushing.promise,
    sharingProgress: () => snapshot(String(fake.lastCall("confirmSharingPush")?.at(-1))),
  });
  const m = await mount(fake, undefined, { pollIntervalMs: POLL_MS });
  t.mock.timers.enable({ apis: ["setTimeout"] });
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  snapshot = (requestId) => ({
    active: true,
    operation: "push",
    stage: "writing_objects",
    done: 1024,
    total: 3426,
    client_request_id: requestId,
  });

  const confirming = m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  await poll(t, 2);
  m.sync();
  // Beside the control that started it.
  assert.equal(m.progress("push").hidden, false);
  assert.equal(m.progress("push").textContent, "Writing the checkpoint's files into the origin (1024/3426)");
  assert.equal(m.doc.getElementById("busyLine")!.hidden, true, "the toolbar's working line is its own actions'");

  snapshot = (requestId) => ({
    active: true,
    operation: "push",
    stage: "writing_checkpoint",
    client_request_id: requestId,
  });
  await poll(t, 2);
  m.sync();
  assert.equal(m.progress("push").textContent, "Writing the checkpoint");
  assert.deepEqual(m.fake.lastCall("sharingProgress"), ["sharingProgress", GROUP]);

  pushing.resolve(PUSHED);
  await confirming;
  assert.equal(m.progress("push").hidden, true);
  assert.equal(postsOfType("state").at(-1)!.progressLine, null);
  const polled = m.fake.count("sharingProgress");
  await poll(t, 3);
  assert.equal(m.fake.count("sharingProgress"), polled, "the poll stops once the request answers");
  m.close();
});

test("another client's operation of the origin leaves the working line alone", async (t) => {
  const previewing = deferred<unknown>();
  const fake = fakeClient({
    previewSharingPull: () => previewing.promise,
    sharingProgress: () => ({
      active: true,
      operation: "pull",
      stage: "finishing",
      done: 3,
      total: 9,
      client_request_id: "a-request-of-another-client",
    }),
  });
  const m = await mount(fake, undefined, { pollIntervalMs: POLL_MS });
  t.mock.timers.enable({ apis: ["setTimeout"] });

  await selectCheckpoint(m, C_COMPLETE);
  (m.doc.querySelector('[data-home-act="pull"]') as HTMLButtonElement).click();
  const preparing = m.forward();
  await poll(t, 3);
  m.sync();

  assert.ok(m.fake.count("sharingProgress") >= 2);
  assert.equal(m.rowProgress(C_COMPLETE), "Working…", "on the row the Pull was asked from");
  previewing.resolve({ ok: true, ...pullPreview() });
  await preparing;
  m.close();
});

test("a stage of the panel's own that names a checkpoint shows it abbreviated", async (t) => {
  const diffing = deferred<SharingDiffResponse>();
  let holdDiff = false;
  const fake = fakeClient({
    sharingDiff: () => holdDiff ? diffing.promise : ({left: "workspace", right: SIDE, families: {}}),
    sharingProgress: () => ({
      active: true,
      operation: "diff",
      stage: "materializing",
      done: 0,
      total: 1,
      detail: C_COMPLETE,
      client_request_id: String(fake.lastCall("sharingDiff")?.at(-1)),
    }),
  });
  const m = await mount(fake, undefined, { pollIntervalMs: POLL_MS });
  t.mock.timers.enable({ apis: ["setTimeout"] });

  await selectCheckpoint(m, C_COMPLETE);
  holdDiff = true;
  const running = m.send({ type: "diff", checkpoint: C_COMPLETE });
  await poll(t, 2);
  m.sync();

  assert.equal(m.rowProgress(C_COMPLETE), "Reading checkpoint 222222222222 (0/1)");
  diffing.resolve({ left: "workspace", right: SIDE, families: {} } as unknown as SharingDiffResponse);
  await running;
  m.close();
});

test("a failed progress read leaves the poll running, and the next read names the stage", async (t) => {
  const diffing = deferred<SharingDiffResponse>();
  let holdDiff = false;
  let reads = 0;
  const fake = fakeClient({
    sharingDiff: () => holdDiff ? diffing.promise : ({left: "workspace", right: SIDE, families: {}}),
    sharingProgress: () => {
      reads += 1;
      if (reads === 1) {
        throw new Error("connect ECONNREFUSED");
      }
      return {
        active: true,
        operation: "diff",
        stage: "comparing",
        client_request_id: String(fake.lastCall("sharingDiff")?.at(-1)),
      };
    },
  });
  const m = await mount(fake, undefined, { pollIntervalMs: POLL_MS });
  t.mock.timers.enable({ apis: ["setTimeout"] });
  await selectCheckpoint(m, C_COMPLETE);
  holdDiff = true;
  const running = m.send({ type: "diff", checkpoint: C_COMPLETE });
  await poll(t, 4);
  m.sync();
  assert.ok(reads >= 2, "the poll read again after the failure");
  assert.equal(m.rowProgress(C_COMPLETE), "Comparing");
  diffing.resolve({ left: "workspace", right: SIDE, families: {} } as unknown as SharingDiffResponse);
  await running;
  m.close();
});

test("a panel closed and opened again while its request runs names the request's stage again", async (t) => {
  const pushing = deferred<unknown>();
  let stage: SharingProgress["stage"] = "writing_objects";
  const fake = fakeClient({
    previewSharingPush: () => PUSH_PREVIEW,
    confirmSharingPush: () => pushing.promise,
    sharingProgress: () => ({
      active: true,
      operation: "push",
      stage,
      client_request_id: String(fake.lastCall("confirmSharingPush")?.at(-1)),
    }),
  });
  const m = await mount(fake, undefined, { pollIntervalMs: POLL_MS });
  t.mock.timers.enable({ apis: ["setTimeout"] });
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  const confirming = m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  await poll(t, 2);
  assert.equal(postsOfType("state").at(-1)!.progressLine, "Writing the checkpoint's files into the origin");

  recorded.webviewPanels.at(-1)!.dispose();
  await poll(t, 2);
  stage = "verifying";
  await m.panel.open();
  recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  assert.equal(postsOfType("state").at(-1)!.busy, "push");
  assert.equal(postsOfType("state").at(-1)!.progressLine, null, "no stage is shown that was read before the close");
  await poll(t, 2);
  assert.equal(postsOfType("state").at(-1)!.progressLine, "Verifying the files in the origin");

  pushing.resolve(PUSHED);
  await confirming;
  m.close();
});

test("a progress read answering after the panel closed does not name a stage in the panel opened again", async (t) => {
  const pushing = deferred<unknown>();
  const held = deferred<SharingProgress>();
  let reads = 0;
  let stage: SharingProgress["stage"] = "verifying";
  const fake = fakeClient({
    previewSharingPush: () => PUSH_PREVIEW,
    confirmSharingPush: () => pushing.promise,
    sharingProgress: () => {
      reads += 1;
      if (reads === 1) {
        return held.promise;
      }
      return {
        active: true,
        operation: "push",
        stage,
        client_request_id: String(fake.lastCall("confirmSharingPush")?.at(-1)),
      };
    },
  });
  const m = await mount(fake, undefined, { pollIntervalMs: POLL_MS });
  t.mock.timers.enable({ apis: ["setTimeout"] });
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  const confirming = m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  await poll(t, 2);
  assert.equal(reads, 1, "the first read is held");

  recorded.webviewPanels.at(-1)!.dispose();
  held.resolve({
    active: true,
    operation: "push",
    stage: "writing_objects",
    client_request_id: String(fake.lastCall("confirmSharingPush")?.at(-1)),
  });
  await new Promise((resolve) => setImmediate(resolve));
  await m.panel.open();
  recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  assert.equal(postsOfType("state").at(-1)!.progressLine, null, "the read taken before the close names nothing");
  await poll(t, 2);
  assert.equal(postsOfType("state").at(-1)!.progressLine, "Verifying the files in the origin");

  stage = "recording";
  pushing.resolve(PUSHED);
  await confirming;
  m.close();
});

// ---- the panel catches up with what changed while no event stream was open -----------

test("the hello a new event stream opens with reads every part again", async () => {
  // A fresh stream announces nothing that changed while no stream was open; its
  // first frame is `hello`.
  let origins = [ORIGINS[0]];
  const m = await mount(fakeClient({ sharingOrigins: () => origins }));
  assert.equal(m.row("origins", PERSONAL), undefined);
  const checkpoints = m.fake.count("sharingCheckpoints");
  const drafts = m.fake.count("sharingDraft");

  origins = ORIGINS;
  await m.fire("hello");
  assert.ok(m.row("origins", PERSONAL), "an origin attached while the stream was down is listed");
  assert.equal(m.fake.count("sharingCheckpoints"), checkpoints + 1);
  assert.equal(m.fake.count("sharingDraft"), drafts + 1);
  assert.deepEqual(m.fake.lastCall("sharingCheckpoints"), ["sharingCheckpoints", GROUP]);
  m.close();
});

// ---- a Push that lands ---------------------------------------------------------------

test("the Push dialog starts empty after a Push that lands while a focus on another origin waits", async () => {
  const pushing = deferred<unknown>();
  const m = await mount(
    fakeClient({
      sharingOrigins: () => FOCUS_ORIGINS,
      previewSharingPush: () => PUSH_PREVIEW,
      confirmSharingPush: () => pushing.promise,
    })
  );
  field(m, "collaboratorName").value = "Ada";
  field(m, "pushLabel").value = "Alpha label";
  field(m, "pushMessage").value = "Alpha message";
  (m.doc.getElementById("preparePush") as HTMLButtonElement).click();
  await m.forward();
  const confirming = m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  await new Promise((resolve) => setImmediate(resolve));
  await m.panel.open({ originId: PERSONAL });
  pushing.resolve(PUSHED);
  await confirming;

  assert.equal(postsOfType("state").at(-1)!.selected, PERSONAL);
  assert.equal(field(m, "pushLabel").value, "");
  assert.equal(field(m, "pushMessage").value, "");
  (m.doc.getElementById("preparePush") as HTMLButtonElement).click();
  assert.equal(field(m, "collaboratorName").value, "");
  assert.equal(field(m, "collaboratorName").closest("details")!.open, true);
  assert.equal(m.doc.activeElement, field(m, "collaboratorName"));
  assert.equal(m.fake.count("previewSharingPush"), 1, "the second origin needs its own publisher");
  m.close();
});

test("the checkpoint a Push publishes is listed as soon as the Push answers", async () => {
  const published: SharingCheckpointRow = {
    checkpoint_id: hex("9"),
    arrival: "complete",
    detail: null,
    database_modified: false,
    database_warning: null,
    collaborator_name: "Ada",
    created_at: "2026-09-27T11:00:00Z",
    created_with: { backend: "0.1.16", frontend: "0.1.16" },
    parents: [C_BASE],
    scope: [],
    note: NO_NOTE,
  };
  let rows = CHECKPOINTS;
  const m = await mount(
    historyOf([], {
      sharingCheckpoints: (originId: string) => ({ origin_id: originId, checkpoints: originId === GROUP ? rows : [] }),
      previewSharingPush: () => PUSH_PREVIEW,
      confirmSharingPush: () => {
        rows = [...CHECKPOINTS, published];
        return PUSHED;
      },
    })
  );
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  assert.equal(m.row("checkpoints", hex("9")), undefined);
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  assert.ok(m.row("checkpoints", hex("9")), "the new checkpoint is in the history");
  assert.deepEqual(m.fake.lastCall("sharingCheckpoints"), ["sharingCheckpoints", GROUP]);
  m.close();
});

// ---- a note's untouched field ------------------------------------------------------

test("a note field left as the editor showed it is not sent, whatever its stored form", async () => {
  // A note written outside the panel: surrounding spaces, a label with a line
  // break its input cannot show, a message with CRLF its textarea shows as LF.
  const stored = withNote({ label: "  Two-loop\ncheck ", message: "Agrees\r\nwith it.  " });
  const rows = CHECKPOINTS.map((row) => (row.checkpoint_id === C_COMPLETE ? { ...row, note: stored } : row));
  const m = await mount(
    historyOf(rows, {
      setSharingNote: (_o: string, checkpoint: string, _n: string, fields: Record<string, string>) => ({
        ok: true,
        origin_id: GROUP,
        checkpoint_id: checkpoint,
        note: { ...stored, ...fields },
      }),
    })
  );
  await openNote(m, C_COMPLETE);
  field(m, "noteName").value = "Bob";
  field(m, "noteName").dispatchEvent(new m.doc.defaultView!.Event("input"));
  (m.doc.getElementById("saveNote") as HTMLButtonElement).click();
  await m.forward();
  assert.equal(m.fake.count("setSharingNote"), 0, "nothing was changed, so nothing is sent");
  assert.equal(m.doc.getElementById("noteZone")!.hidden, true);

  await openNote(m, C_COMPLETE);
  field(m, "noteName").value = "Bob";
  field(m, "noteName").dispatchEvent(new m.doc.defaultView!.Event("input"));
  field(m, "noteMessage").value = "Revised.";
  (m.doc.getElementById("saveNote") as HTMLButtonElement).click();
  await m.forward();
  assert.deepEqual(m.fake.lastCall("setSharingNote"), ["setSharingNote", GROUP, C_COMPLETE, "Bob", { message: "Revised." }]);
  m.close();
});

test("a refused apply whose answers conflict names each set and marks its choices", async () => {
  // R54: taking the preprint and the journal version both as the workspace's
  // one paper. Neither answer applies: the preview to apply next names the two
  // as one set, and shows both choices open with the conflicting mark.
  const held = { family: "literature_entry", id: "texkey:Ada:2025" };
  const overlap = (paper: string): SharingChoice => ({
    choice_id: `overlap:literature_entry:${paper}:literature_entry:${held.id}`,
    kind: "overlap",
    unit: { family: "literature_entry", id: paper },
    options: ["workspace", SIDE],
    selected: null,
    sources: [SIDE],
    contribution: { family: "literature_entry", id: paper },
    fields: [],
    related: held,
  });
  const preprint = overlap("arxiv:2501.00001");
  const journal = overlap("doi:10.1/x");
  const both = [preprint.choice_id, journal.choice_id];
  const offered = pullPreview({
    plan: { ...pullPreview().plan, writes: {} },
    choices: [preprint, journal],
    unresolved: both,
  });
  const notice = `2 choice(s) are unresolved: ${both.join(", ")}.`;
  const answered = pullPreview({
    preview_id: "prev-conflicted",
    notice,
    plan: { ...offered.plan, conflicts: [both] },
    choices: [preprint, journal],
    unresolved: both,
  });
  const m = await mount(
    fakeClient({
      previewSharingPull: () => ({ ok: true, ...offered }),
      applySharingPull: () => ({ ok: false, errors: [{ message: notice }], preview: answered }),
    })
  );
  await preparePull(m);
  assert.equal(m.doc.querySelector("#conflicts [data-conflicts]"), null, "nothing conflicts yet");
  for (const choice of [preprint, journal]) {
    ((await selectReview(m, choice.choice_id)).querySelector(`input[data-option="${SIDE}"]`) as HTMLInputElement).click();
    await m.forward();
  }
  await m.send({ type: "apply" });

  const sets = [...m.doc.querySelectorAll("#conflicts [data-conflict]")];
  assert.equal(sets.length, 1);
  assert.deepEqual(
    [...sets[0].querySelectorAll("[data-conflict-choice]")].map((node) => node.getAttribute("data-conflict-choice")),
    both
  );
  assert.match(sets[0].textContent ?? "", /texkey:Ada:2025/);
  for (const choiceId of both) {
    const row = m.choice(choiceId)!;
    assert.ok(row.classList.contains("sh-open"), "a conflicting choice is shown open");
    assert.ok(row.querySelector("[data-conflicting]"), "and carries the conflicting mark");
  }
  assert.equal(m.choice("unit:node:node-aa11"), undefined);
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, true);
  m.close();
});

test("changing a removal hides the stale result until the recomputed plan arrives", async () => {
  let complete!: (value: unknown) => void;
  const m = await mount(fakeClient({ resolveSharingPreview: () => new Promise(resolve => { complete = resolve; }) }));
  await preparePull(m);
  const sending = m.send({ type: "answer", choiceId: "removal:node:node-ee55", answer: "deleted" });
  await new Promise(resolve => setImmediate(resolve));
  m.sync();
  assert.equal((m.doc.getElementById("previewFacts") as HTMLElement).hidden, true);
  assert.equal(m.doc.getElementById("reviewPlanChanges")!.hidden, true);
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, true);
  assert.match(m.text("previewUpdatingText"), /Updating/);
  assert.equal((m.doc.getElementById("preparePush") as HTMLButtonElement).disabled, true);
  assert.equal((m.doc.getElementById("policySelect") as HTMLSelectElement).disabled, true);
  await m.send({ type: "apply" });
  assert.equal(m.fake.count("applySharingPull"), 0);
  const updated = pullPreview({ preview_id: "prev-resolved" });
  updated.plan = { ...updated.plan, removals: [{ family: "node", id: "node-ee55", decision: "deleted" }], deletions: [{ family: "node", id: "node-ee55" }] };
  updated.choices = updated.choices.map(choice => choice.choice_id === "removal:node:node-ee55" ? { ...choice, selected: "deleted" } : choice);
  complete({ ok: true, ...updated });
  await sending;
  assert.equal((m.doc.getElementById("previewFacts") as HTMLElement).hidden, false);
  assert.equal(m.doc.getElementById("reviewPlanChanges")!.hidden, false);
  assert.deepEqual(m.planItems("removals"), ["node-ee55: deleted"]);
  assert.ok(m.planItems("deletions").some(text => text.includes("node-ee55")));
  m.close();
});

test("rapid answer changes resolve in order and only the latest response enables Apply", async () => {
  const replies: Array<(value: unknown) => void> = [];
  const m = await mount(fakeClient({ resolveSharingPreview: () => new Promise(resolve => { replies.push(resolve); }) }));
  await preparePull(m);
  const first = m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "workspace" });
  await new Promise(resolve => setImmediate(resolve));
  await m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: SIDE });
  const selected = (id: string, answer: string) => pullPreview({ preview_id: id, unresolved: [], choices: pullPreview().choices.map(c => c.choice_id === "unit:node:node-aa11" ? { ...c, selected: answer } : c) });
  replies[0]({ ok: true, ...selected("prev-first", "workspace") });
  await new Promise(resolve => setImmediate(resolve));
  m.sync();
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, true);
  assert.deepEqual(sent(m.fake.lastCall("resolveSharingPreview")).slice(1), [GROUP, "pull", "prev-first", { "unit:node:node-aa11": SIDE }]);
  replies[1]({ ok: true, ...selected("prev-latest", SIDE) });
  await first;
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, false);
  assert.equal((postsOfType("state").at(-1)!.preview as SharingPreview).preview_id, "prev-latest");
  m.close();
});

test("failed answer resolution stays unavailable until Retry and discard ignores its response", async () => {
  let succeed = false;
  const m = await mount(fakeClient({ resolveSharingPreview: () => succeed
    ? { ok: true, ...pullPreview({ choices: pullPreview().choices.map(c => ({ ...c, selected: c.choice_id === "unit:node:node-aa11" ? "workspace" : c.selected })), unresolved: [] }) }
    : Promise.reject(new Error("engine disconnected")) }));
  await preparePull(m);
  await m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "workspace" });
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, true);
  assert.match(m.outcome("preview"), /engine disconnected/);
  succeed = true;
  await m.send({ type: "resolve_answers" });
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, false);
  m.close();

  let reply!: (value: unknown) => void;
  const pending = await mount(fakeClient({ resolveSharingPreview: () => new Promise(resolve => { reply = resolve; }) }));
  await preparePull(pending);
  const request = pending.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "workspace" });
  await new Promise(resolve => setImmediate(resolve));
  await pending.send({ type: "discard_preview" });
  reply({ ok: true, ...pullPreview() });
  await request;
  assert.equal((pending.doc.getElementById("previewZone") as HTMLElement).hidden, true);
  pending.close();
});

test("checkpoint inspection shows scientific contents, escapes untrusted content, and lists the records that refer to the unit by its family and id", async () => {
  const m = await mount(fakeClient({
    sharingUnit: (_origin: string, _checkpoint: string, family: string) => ({ origin_id: GROUP, checkpoint_id: C_COMPLETE, family, id: "node-aa11", shape: "unit", content: { label: "Focusing theorem", content: "<script>not executed</script> dθ/dλ ≤ −θ²/2" }, database_modified: false, database_warning: null }),
    // The node's assessment shares the node's id; it and the provenance each
    // refer to the node. A second node has a record of its own.
    sharingContents: () => ({ origin_id: GROUP, checkpoint_id: C_COMPLETE, units: [
      { family: "node", id: "node-aa11", shape: "unit", name: "Focusing theorem", related: [] },
      { family: "node_assessment", id: "node-aa11", shape: "unit", name: "assessment of Focusing theorem", related: [{ family: "node", id: "node-aa11" }] },
      { family: "node_provenance", id: "proof-1", shape: "unit", name: "Symbolic calculation", related: [{ family: "node", id: "node-aa11" }] },
      { family: "node", id: "node-bb22", shape: "unit", name: "Expansion bound", related: [] },
      { family: "node_provenance", id: "proof-2", shape: "unit", name: "Other calculation", related: [{ family: "node", id: "node-bb22" }] },
    ], database_modified: false, database_warning: null }),
  }));
  await m.send({ type: "inspect_unit", checkpoint: C_COMPLETE, family: "node", id: "node-aa11" });
  const shown = inspector(m);
  assert.equal(shown.args[2], vscode.ViewColumn.Beside, "the inspection opens beside the panel");
  assert.match(shown.text("inspectedContent"), /dθ\/dλ/);
  assert.match(shown.text("inspectedContent"), /workspace calculation/);
  assert.match(shown.text("inspectedContent"), /Related evidence and records/);
  assert.match(shown.text("inspectedContent"), /Symbolic calculation/);
  assert.match(shown.text("inspectedContent"), /assessment of Focusing theorem/);
  assert.doesNotMatch(shown.text("inspectedContent"), /Other calculation/, "a record of another node is not listed");
  assert.equal(shown.doc.querySelector("#inspectedContent script"), null);
  // Under the assessment, nothing refers to it: the records that refer to its
  // node are not listed.
  await m.send({ type: "inspect_unit", checkpoint: C_COMPLETE, family: "node_assessment", id: "node-aa11" });
  shown.sync();
  assert.equal(shown.text("inspectionTitle"), "assessment of Focusing theorem");
  assert.doesNotMatch(shown.text("inspectedContent"), /Related evidence and records/);
  assert.doesNotMatch(shown.text("inspectedContent"), /Symbolic calculation/);
  assert.equal(m.fake.count("applySharingPull"), 0);
  shown.close();
  m.close();
});

test("a choice's comparison stays while its answer resolves, follows the preview it answers with, and says when none offers it", async () => {
  let reads = 0;
  const reply = deferred<unknown>();
  const m = await mount(fakeClient({
    sharingPreviewChoice: (_origin: string, _op: string, preview_id: string) => ({ preview_id, sides: [
      { side: "workspace", role: "Selected record", family: "node", id: "node-aa11", shape: "unit", references: [], content: { content: `mine ${++reads}` } }, { side: SIDE, role: "Selected record", family: "node", id: "node-aa11", shape: "unit", references: [], content: { content: "theirs" } },
    ] }),
    resolveSharingPreview: () => reply.promise,
    applySharingPull: () => APPLIED,
  }));
  await preparePull(m);
  await m.send({ type: "inspect_choice", previewId: m.previewId(), choiceId: "unit:node:node-aa11" });
  const shown = inspector(m);
  assert.match(shown.text("inspectedContent"), /Contents compared by this preview/);
  assert.match(shown.text("inspectedContent"), /mine 1/);
  assert.deepEqual(m.fake.lastCall("sharingPreviewChoice")?.slice(1), [GROUP, "pull", pullPreview().preview_id, "unit:node:node-aa11"]);
  const opened = postsOfType("inspection").at(-1)!.view as { opened: number };

  // While the answer resolves, the comparison stands as it was read.
  const answering = m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "keep_both" });
  await new Promise((resolve) => setImmediate(resolve));
  shown.sync();
  assert.equal(shown.doc.querySelector("[data-retired]"), null);
  assert.match(shown.text("inspectedContent"), /mine 1/);

  // The preview the resolution answers with still offers the choice: the
  // comparison is read again from it, in place, taking no focus.
  reply.resolve({ ok: true, ...pullPreview({ preview_id: "prev-resolved", answers: { "unit:node:node-aa11": "keep_both" }, unresolved: [] }) });
  await answering;
  await new Promise((resolve) => setImmediate(resolve));
  shown.sync();
  assert.deepEqual(m.fake.lastCall("sharingPreviewChoice")?.slice(1), [GROUP, "pull", "prev-resolved", "unit:node:node-aa11"]);
  assert.match(shown.text("inspectedContent"), /mine 2/);
  assert.equal((postsOfType("inspection").at(-1)!.view as { opened: number }).opened, opened.opened);

  // Applied, the preview is no longer shown: the view says so and offers nothing.
  await m.send({ type: "apply" });
  shown.sync();
  assert.ok(shown.doc.querySelector("[data-retired]"));
  assert.equal(shown.text("inspectedContent"), "This choice is no longer offered: the preview was applied or discarded, or no longer asks it.");
  assert.equal(shown.doc.querySelectorAll("#inspectedContent button").length, 0);
  assert.equal(m.fake.count("sharingPreviewChoice"), 2);
  shown.close();
  m.close();
});

test("a resolution that no longer offers the inspected choice retires its comparison", async () => {
  const m = await mount(fakeClient({
    sharingPreviewChoice: (_origin: string, _op: string, preview_id: string) => ({ preview_id, sides: [
      { side: "workspace", role: "Selected record", family: "node", id: "node-aa11", shape: "unit", references: [], content: { content: "mine" } }, { side: SIDE, role: "Selected record", family: "node", id: "node-aa11", shape: "unit", references: [], content: { content: "theirs" } },
    ] }),
    resolveSharingPreview: () => ({
      ok: true,
      ...pullPreview({ preview_id: "prev-resolved", choices: pullPreview().choices.filter((choice) => choice.choice_id !== "label:node:node-cc33"), unresolved: [] }),
    }),
  }));
  await preparePull(m);
  await m.send({ type: "inspect_choice", previewId: m.previewId(), choiceId: "label:node:node-cc33" });
  await m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "workspace" });
  const shown = inspector(m);
  assert.ok(shown.doc.querySelector("[data-retired]"));
  assert.equal(m.fake.calls.filter((call) => call[0] === "sharingPreviewChoice" && call[4] === "label:node:node-cc33").length, 1);
  shown.close();
  m.close();
});

test("a removed Diff record inspects the workspace and explicitly names its absence", async () => {
  const m = await mount();
  await m.send({ type: "inspect_unit", checkpoint: C_COMPLETE, family: "node", id: "node-aa11", absentIncoming: true });
  assert.equal(m.fake.count("sharingUnit"), 0);
  const shown = inspector(m);
  assert.match(shown.text("inspectedContent"), /Absent from this checkpoint/);
  assert.match(shown.text("inspectedContent"), /workspace calculation/);
  assert.equal((shown.doc.getElementById("contentsBrowser") as HTMLDetailsElement).open, false);
  shown.close();
  m.close();
});

test("keyboard focus stays on an answered radio while consequences are recomputed", async () => {
  const m = await mount();
  await preparePull(m);
  const radio = (await selectReview(m, "unit:node:node-aa11")).querySelector<HTMLInputElement>('[data-option="keep_both"]')!;
  radio.focus();
  radio.click();
  await m.forward();
  assert.equal(m.doc.activeElement?.getAttribute("data-option"), "keep_both");
  m.close();
});

test("an answer reply or failure from a previous origin cannot appear on the new origin", async () => {
  for (const failed of [false, true]) {
    const reply = deferred<any>();
    const m = await mount(fakeClient({ resolveSharingPreview: () => reply.promise.then(value => {
      if (failed) { throw new Error("obsolete failure"); }
      return value;
    }) }));
    await preparePull(m);
    const sending = m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "workspace" });
    await new Promise(resolve => setImmediate(resolve));
    await m.send({ type: "select_origin", originId: PERSONAL });
    reply.resolve({ ok: true, ...pullPreview() });
    await sending;
    assert.equal((m.doc.getElementById("previewZone") as HTMLElement).hidden, true);
    assert.doesNotMatch(m.text("errorLine"), /obsolete failure/);
    m.close();
  }
});

test("an inspection response cannot replace a later selected record or origin", async () => {
  const first = deferred<unknown>();
  const m = await mount(fakeClient({ sharingUnit: (_o, _c, _f, id) => id === "first" ? first.promise : { content: { content: "second record" } } }));
  const pending = m.send({ type: "inspect_unit", checkpoint: C_COMPLETE, family: "node", id: "first" });
  await new Promise(resolve => setImmediate(resolve));
  await m.send({ type: "inspect_unit", checkpoint: C_COMPLETE, family: "node", id: "second" });
  first.resolve({ content: { content: "obsolete first record" } });
  await pending;
  const shown = inspector(m);
  assert.match(shown.text("inspectedContent"), /second record/);
  assert.doesNotMatch(shown.text("inspectedContent"), /obsolete first/);
  await m.send({ type: "select_origin", originId: PERSONAL });
  assert.equal(shown.view.__disposed, true, "the inspection closes with the origin it read");
  shown.close();
  m.close();
});

test("a fresh panel discovers and retries the exact confirmed Push attempt", async () => {
  let attempts = [{ attempt_id: "push-retained", checkpoint_id: C_COMPLETE, state: "objects_written", detail: "Folder unavailable" }];
  const m = await mount(fakeClient({
    sharingPushAttempts: () => attempts,
    confirmSharingPush: () => { attempts = []; return PUSHED; },
  }));
  assert.match(m.text("persistentAttempts"), /Unfinished Push/);
  assert.equal((m.doc.getElementById("preparePush") as HTMLButtonElement).disabled, true);
  await m.send({ type: "retry_push", attemptId: "push-retained" });
  assert.deepEqual(m.fake.lastCall("confirmSharingPush")?.slice(1, 3), [GROUP, "push-retained"]);
  assert.equal(m.fake.count("previewSharingPush"), 0);
  assert.equal(m.text("persistentAttempts"), "");
  m.close();
});

test("Personal restore is an explicit action and preserves a refusal", async () => {
  const m = await mount(fakeClient({
    sharingOrigins: () => [{ ...ORIGINS[1], available: true }],
    sharingCheckpoints: () => ({ checkpoints: [CHECKPOINTS[0]] }),
    restoreSharingWorkspace: () => ({ ok: false, errors: [{ message: "The workspace already holds research state." }] }),
  }));
  await selectCheckpoint(m, C_COMPLETE);
  assert.ok(m.doc.querySelector('[data-home-act="restore"]'));
  responses.showWarningMessage.push("Restore workspace");
  await m.send({ type: "restore", checkpoint: C_COMPLETE });
  assert.deepEqual(m.fake.lastCall("restoreSharingWorkspace")?.slice(1, 3), [ORIGINS[1].folder, C_COMPLETE]);
  assert.match(m.rowOutcome(C_COMPLETE), /already holds research/);
  assert.equal(m.fake.count("applySharingPull"), 0);
  m.close();
});

/** Delay one client acquisition while independent host messages still run. */
async function mountWithClientGate(fake = fakeClient()) {
  let nextClient: Promise<BackendClient | undefined> | undefined;
  const m = await mount(fake, undefined, { clientProvider: () => {
    const pending = nextClient;
    nextClient = undefined;
    return pending ?? Promise.resolve(fake.client);
  } });
  return { ...m, pauseClient: () => {
    const gate = deferred<BackendClient | undefined>();
    nextClient = gate.promise;
    return gate;
  } };
}

for (const operation of ["pull", "move_base"] as const) {
  test(`${operation} Apply owns its answers while acquiring the client and waiting for the response`, async () => {
    const applying = deferred<SharingApplyResponse>();
    const preview = pullPreview({ operation });
    const fake = fakeClient({
      previewSharingPull: () => ({ ok: true, ...preview }),
      previewSharingMoveBase: () => ({ ok: true, ...preview }),
      applySharingPull: () => applying.promise,
      applySharingMoveBase: () => applying.promise,
    });
    const m = await mountWithClientGate(fake);
    await m.send({ type: operation === "pull" ? "pull_preview" : "move_base_preview", checkpoint: C_COMPLETE });
    await answerKeepBoth(m);
    const resolvedCount = fake.count("resolveSharingPreview");
    const acquiring = m.pauseClient();
    const running = m.send({ type: "apply" });
    await new Promise(resolve => setImmediate(resolve));
    await m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "workspace" });
    await m.send({ type: "resolve_answers" });
    await m.send({ type: "discard_preview" });
    await m.send({ type: "select_origin", originId: PERSONAL });
    let state = postsOfType("state").at(-1)!;
    assert.equal(state.busy, "apply");
    assert.equal(state.selected, GROUP);
    assert.equal(state.previewDirty, false);
    assert.equal(state.resolvingAnswers, false);
    assert.deepEqual(state.answers, { "unit:node:node-aa11": "keep_both" });
    acquiring.resolve(fake.client);
    await new Promise(resolve => setImmediate(resolve));
    const method = operation === "pull" ? "applySharingPull" : "applySharingMoveBase";
    assert.deepEqual(sentApply(fake.lastCall(method)), [method, GROUP, "prev-resolution-1", { "unit:node:node-aa11": "keep_both" }, false]);
    await m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: SIDE });
    assert.equal(fake.count("resolveSharingPreview"), resolvedCount);
    applying.resolve(APPLIED);
    await running;
    state = postsOfType("state").at(-1)!;
    assert.equal(state.preview, null);
    assert.equal(state.previewDirty, false);
    assert.equal(state.resolvingAnswers, false);
    assert.equal(state.busy, null);
    m.close();
  });
}

test("Apply sends nothing if origin removal invalidates its preview while the client is pending", async () => {
  let origins = ORIGINS;
  const fake = fakeClient({ sharingOrigins: () => origins, applySharingPull: () => APPLIED });
  const m = await mountWithClientGate(fake);
  await preparePull(m);
  await answerKeepBoth(m);
  const acquiring = m.pauseClient();
  const running = m.send({ type: "apply" });
  await new Promise(resolve => setImmediate(resolve));
  origins = ORIGINS.filter(origin => origin.origin_id !== GROUP);
  await m.fire("sharing_origins_changed");
  acquiring.resolve(undefined);
  await running;
  const state = postsOfType("state").at(-1)!;
  assert.equal(fake.count("applySharingPull"), 0);
  assert.equal(state.selected, PERSONAL);
  assert.equal(state.preview, null);
  assert.deepEqual(state.outcomes, {});
  assert.equal(state.busy, null);
  m.close();
});

test("a modified-database consent cannot resend Apply after its origin disappears", async () => {
  const consent = deferred<string>();
  let origins = ORIGINS;
  const fake = fakeClient({ sharingOrigins: () => origins, applySharingPull: () => ASKED });
  const m = await mount(fake);
  await preparePull(m);
  await answerKeepBoth(m);
  responses.showWarningMessage.push(consent.promise);
  const running = m.send({ type: "apply" });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(recorded.showWarningMessage.length, 1);
  origins = ORIGINS.filter(origin => origin.origin_id !== GROUP);
  await m.fire("sharing_origins_changed");
  consent.resolve("Load anyway");
  await running;
  assert.equal(fake.count("applySharingPull"), 1);
  assert.equal(postsOfType("state").at(-1)!.selected, PERSONAL);
  assert.equal(postsOfType("state").at(-1)!.preview, null);
  assert.deepEqual(postsOfType("state").at(-1)!.outcomes, {});
  m.close();
});

for (const action of ["newer answer", "discard", "switch origin"] as const) {
  test(`answer resolution rechecks ${action} after acquiring its client`, async () => {
    const m = await mountWithClientGate();
    await preparePull(m);
    const acquiring = m.pauseClient();
    const running = m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "workspace" });
    await new Promise(resolve => setImmediate(resolve));
    if (action === "newer answer") {
      await m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: SIDE });
    } else if (action === "discard") {
      await m.send({ type: "discard_preview" });
    } else {
      await m.send({ type: "select_origin", originId: PERSONAL });
    }
    acquiring.resolve(m.fake.client);
    await running;
    if (action === "newer answer") {
      assert.equal(m.fake.count("resolveSharingPreview"), 1);
      assert.deepEqual(sent(m.fake.lastCall("resolveSharingPreview")).at(-1), { "unit:node:node-aa11": SIDE });
    } else {
      assert.equal(m.fake.count("resolveSharingPreview"), 0);
      assert.equal(postsOfType("state").at(-1)!.preview, null);
    }
    assert.equal(postsOfType("state").at(-1)!.resolvingAnswers, false);
    m.close();
  });
}

// ---- the resolve flow and the previews the daemon holds (sweep 2026-10-04) ----------

const MOVED = "The inputs to this preview changed since it was prepared; the preview has been prepared again over the current state.";

/** The discards the panel asked of the daemon, by preview id. */
function discarded(m: Mounted): string[] {
  return m.fake.calls.filter((call) => call[0] === "discardSharingPreview").map((call) => String(call[3]));
}

/** Answer the removal choice from its own radio. */
async function answerDeleted(m: Mounted): Promise<void> {
  const radio = (await selectReview(m, "removal:node:node-ee55")).querySelector('input[data-option="deleted"]') as HTMLInputElement;
  radio.click();
  await m.forward();
}

test("an older reply that dropped an answer is believed, and its notice stays through the next", async () => {
  // extension-001: the reply rebuilt the preview over moved inputs and dropped
  // keep_both while the removal was being answered; keep_both is not sent again,
  // and the notice outlives the follow-up reply that carries none.
  const replies: Array<(value: unknown) => void> = [];
  const m = await mount(fakeClient({ resolveSharingPreview: () => new Promise((resolve) => { replies.push(resolve); }) }));
  await preparePull(m);
  const first = m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "keep_both" });
  await new Promise((resolve) => setImmediate(resolve));
  await answerDeleted(m);
  replies[0]({ ok: true, ...pullPreview({ preview_id: "prev-refreshed", notice: MOVED, answers: {} }) });
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(m.fake.lastCall("resolveSharingPreview")?.slice(1, 5), [
    GROUP, "pull", "prev-refreshed", { "removal:node:node-ee55": "deleted" },
  ]);
  const removal = pullPreview().choices.map((choice) =>
    choice.choice_id === "removal:node:node-ee55" ? { ...choice, selected: "deleted" } : choice
  );
  replies[1]({ ok: true, ...pullPreview({ preview_id: "prev-final", answers: { "removal:node:node-ee55": "deleted" }, choices: removal }) });
  await first;
  m.sync();

  const state = postsOfType("state").at(-1)!;
  assert.deepEqual(state.answers, { "removal:node:node-ee55": "deleted" });
  assert.equal((state.preview as SharingPreview).preview_id, "prev-final");
  assert.equal(m.doc.getElementById("previewNotice")!.hidden, false);
  assert.equal(m.text("previewNotice"), MOVED);
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, true, "keep_both was dropped, so its choice is open");
  m.close();
});

test("answers the daemon leaves in conflict keep their choices open and Apply disabled", async () => {
  // extension-003: a conflicting answer is kept in `answers` while its choice
  // stays unresolved with no selection, as the daemon resolves it.
  const conflicting = ["unit:node:node-aa11", "removal:node:node-ee55"];
  const m = await mount(fakeClient({
    resolveSharingPreview: (_origin: string, _operation: string, _id: string, choices: Record<string, string>) => ({
      ok: true,
      ...pullPreview({
        preview_id: "prev-conflict",
        answers: { ...choices },
        choices: pullPreview().choices.map((choice) => conflicting.includes(choice.choice_id) ? { ...choice, selected: null } : choice),
        unresolved: Object.keys(choices).length > 1 ? conflicting : ["unit:node:node-aa11"],
        plan: { ...pullPreview().plan, conflicts: Object.keys(choices).length > 1 ? [conflicting] : [] },
      }),
    }),
  }));
  await preparePull(m);
  await answerKeepBoth(m);
  await answerDeleted(m);

  const state = postsOfType("state").at(-1)!;
  assert.deepEqual(state.open, conflicting);
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, true);
  for (const id of conflicting) {
    assert.ok(m.choice(id)!.querySelector("[data-unresolved]"), `${id} shows unresolved`);
    assert.ok(m.choice(id)!.querySelector("[data-conflicting]"), `${id} shows its conflict`);
  }
  m.close();
});

test("while answers resolve, the controls whose action the panel would refuse are disabled", async () => {
  // extension-004: the Push confirmation, the scope boxes, Revisit and a note's
  // Save wait for the resolution as Apply does, and none asks first.
  const reply = deferred<unknown>();
  const origins = [{ ...ORIGINS[0], scope_ceiling: ["user_notes"] as SharingOrigin["scope_ceiling"] }, ORIGINS[1]];
  const m = await mount(fakeClient({
    sharingOrigins: () => origins,
    sharingDraft: (originId: string) => draftOf(originId, { scope_ceiling: ["user_notes"] }),
    previewSharingPush: () => PUSH_PREVIEW,
    resolveSharingPreview: () => reply.promise,
  }));
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  await preparePull(m);
  await m.send({ type: "edit_note", checkpoint: C_COMPLETE });
  (m.doc.getElementById("noteName") as HTMLInputElement).value = "Ada";
  const resolving = m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "keep_both" });
  await new Promise((resolve) => setImmediate(resolve));
  m.sync();

  assert.equal(postsOfType("state").at(-1)!.resolvingAnswers, true);
  assert.equal((m.doc.getElementById("confirmPush") as HTMLButtonElement).disabled, true);
  assert.equal((m.doc.getElementById("revisitPreview") as HTMLButtonElement).disabled, true);
  assert.equal((m.doc.getElementById("saveNote") as HTMLButtonElement).disabled, true);
  const box = m.doc.querySelector('input[data-scope-key="user_notes"]') as HTMLInputElement;
  assert.equal(box.disabled, true);

  const warnings = recorded.showWarningMessage.length;
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  assert.equal(recorded.showWarningMessage.length, warnings, "no Push is asked about while it would be refused");
  assert.equal(m.fake.count("confirmSharingPush"), 0);
  const states = postsOfType("state").length;
  await m.send({ type: "set_scope", scope: ["user_notes"] });
  assert.equal(m.fake.count("selectSharingScope"), 0);
  assert.ok(postsOfType("state").length > states, "the refusal posts the draft's own selection back");

  reply.resolve({ ok: true, ...pullPreview({ answers: { "unit:node:node-aa11": "keep_both" }, unresolved: [] }) });
  await resolving;
  m.sync();
  assert.equal((m.doc.getElementById("confirmPush") as HTMLButtonElement).disabled, false);
  m.close();
});

for (const leave of ["discard", "switch origin"] as const) {
  test(`a ${leave} releases the panel at once from a resolution still out`, async () => {
    // extension-005, surface-004: the request no longer answers the preview
    // shown, so it holds nothing up; its late reply is dropped by the daemon too.
    const reply = deferred<unknown>();
    const m = await mount(fakeClient({ resolveSharingPreview: () => reply.promise }));
    await preparePull(m);
    const resolving = m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "workspace" });
    await new Promise((resolve) => setImmediate(resolve));
    if (leave === "discard") {
      await m.send({ type: "discard_preview" });
    } else {
      await m.send({ type: "select_origin", originId: PERSONAL });
      await m.send({ type: "select_origin", originId: GROUP });
    }

    assert.equal(postsOfType("state").at(-1)!.resolvingAnswers, false);
    assert.equal((m.doc.getElementById("preparePush") as HTMLButtonElement).disabled, false);
    assert.equal((m.doc.getElementById("btnAddShareFolder") as HTMLButtonElement).disabled, false);
    assert.deepEqual(discarded(m), [pullPreview().preview_id]);
    await m.send({ type: "pull_preview", checkpoint: C_COMPLETE });
    assert.equal(m.fake.count("previewSharingPull"), 2);
    assert.equal(postsOfType("state").at(-1)!.preview !== null, true);

    reply.resolve({ ok: true, ...pullPreview({ preview_id: "prev-late" }) });
    await resolving;
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal((postsOfType("state").at(-1)!.preview as SharingPreview).preview_id, pullPreview().preview_id);
    assert.deepEqual(discarded(m), [pullPreview().preview_id, "prev-late"]);
    m.close();
  });
}

test("the panel has the daemon drop each preview it sets aside", async () => {
  // surface-004: Discard, a policy change preparing another in its place, and an
  // origin switch each release the preview shown.
  let prepared = 0;
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...pullPreview({ preview_id: `prev-${++prepared}` }) }),
  }));
  await preparePull(m);
  await m.send({ type: "prepare_policy", policy: "lower" });
  assert.deepEqual(discarded(m), ["prev-1"]);
  await m.send({ type: "revisit" });
  assert.deepEqual(discarded(m), ["prev-1", "prev-2"]);
  await m.send({ type: "discard_preview" });
  assert.deepEqual(discarded(m), ["prev-1", "prev-2", "prev-3"]);
  await preparePull(m);
  await m.send({ type: "select_origin", originId: PERSONAL });
  assert.deepEqual(discarded(m), ["prev-1", "prev-2", "prev-3", "prev-4"]);
  assert.deepEqual(m.fake.lastCall("discardSharingPreview")?.slice(1), [GROUP, "pull", "prev-4"]);
  m.close();
});

test("a preview the engine lost when it restarted is no longer offered", async () => {
  // extension-007: a Pull or Move Base preview lives in the daemon's memory;
  // a hello from another daemon process means it went with the one that held it.
  let daemon = DAEMON;
  const m = await mount(fakeClient({ health: () => daemon }));
  await preparePull(m);
  await m.fire("hello");
  assert.ok(postsOfType("state").at(-1)!.preview, "the same daemon still holds it");

  daemon = { ...DAEMON, pid: 4343 };
  await m.fire("hello");

  const state = postsOfType("state").at(-1)!;
  assert.equal(state.preview, null);
  assert.equal(m.doc.getElementById("heldPreview")!.hidden, true);
  // Said where the preview was, not on the banner.
  assert.equal(
    m.outcome("preview"),
    "The engine restarted; the Pull preview of Two-loop check (222222222222) is gone. Prepare it again."
  );
  assert.equal(m.doc.getElementById("noticeLine")!.hidden, true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(discarded(m), [pullPreview().preview_id], "the process answering is asked to drop it");
  m.close();
});

test("a preview the restarted engine answered with before its hello is read stays offered", async () => {
  // review r1 N2: the identity compared is the process that answered with the
  // preview, not the one the panel read before it.
  let daemon = DAEMON;
  const m = await mount(fakeClient({ health: () => daemon }));
  daemon = { ...DAEMON, pid: 5555 };
  await preparePull(m);
  await m.fire("hello");

  assert.ok(postsOfType("state").at(-1)!.preview, "the process that holds it answers");
  assert.equal(m.fake.count("discardSharingPreview"), 0);
  m.close();
});

test("a resolve reply's notice stays through the resolutions that follow, a refused apply's until the next", async () => {
  // review r1 N1: an apply's notice may name choices still open, which the next
  // resolution answers, so it shows until then; a resolve reply's notice stays
  // with the preview until it is prepared again, applied or discarded.
  const OPEN = "1 choice(s) are unresolved: unit:node:node-aa11.";
  const notices: Array<string | null> = [null, MOVED, null];
  const m = await mount(fakeClient({
    applySharingPull: () => ({ ok: false, errors: [{ message: OPEN }], preview: pullPreview({ preview_id: "prev-open", notice: OPEN }) }),
    resolveSharingPreview: (_origin: string, _operation: string, _id: string, choices: Record<string, string>) => ({
      ok: true,
      ...pullPreview({ preview_id: `prev-resolved-${notices.length}`, notice: notices.shift() ?? null, answers: { ...choices }, unresolved: [] }),
    }),
  }));
  await preparePull(m);
  await m.send({ type: "apply" });
  assert.equal(m.text("previewNotice"), OPEN);

  const answer = async (value: string) => {
    await m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: value });
    await new Promise((resolve) => setImmediate(resolve));
    m.sync();
  };
  await answer("workspace");
  assert.equal(m.doc.getElementById("previewNotice")!.hidden, true, "the apply's notice is gone once its choice is answered");

  await answer("keep_both");
  assert.equal(m.text("previewNotice"), MOVED);
  await answer("workspace");
  assert.equal(notices.length, 0, "three resolutions ran");
  assert.equal(m.doc.getElementById("previewNotice")!.hidden, false);
  assert.equal(m.text("previewNotice"), MOVED, "the resolve reply's notice stays through the next");
  m.close();
});

test("the next operation's working line never shows the stage of a resolution set aside", async (t) => {
  // review r1 N3: a request that takes over the stage clears the one before it.
  const reply = deferred<unknown>();
  const previewing = deferred<unknown>();
  let prepared = 0;
  const fake = fakeClient({
    resolveSharingPreview: () => reply.promise,
    previewSharingPull: () => (++prepared === 1 ? { ok: true, ...pullPreview() } : previewing.promise),
    sharingProgress: () => ({ active: true, operation: "pull_preview", stage: "planning", client_request_id: String(fake.lastCall("resolveSharingPreview")?.at(-1)) }),
  });
  const m = await mount(fake, undefined, { pollIntervalMs: POLL_MS });
  t.mock.timers.enable({ apis: ["setTimeout"] });
  await preparePull(m);
  const resolving = m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "keep_both" });
  await poll(t, 3);
  m.sync();
  assert.equal(m.text("previewUpdatingText"), "Planning the changes");
  await m.send({ type: "discard_preview" });

  const preparing = m.send({ type: "pull_preview", checkpoint: C_COMPLETE });
  await new Promise((resolve) => setImmediate(resolve));
  m.sync();

  assert.equal(m.rowProgress(C_COMPLETE), "Working…");
  previewing.resolve({ ok: true, ...pullPreview({ preview_id: "prev-2" }) });
  await preparing;
  reply.resolve({ ok: true, ...pullPreview({ preview_id: "prev-late" }) });
  await resolving;
  m.close();
});

test("a resolution names its stage on the panel's updating line", async (t) => {
  // extension-002: the resolve is a request of the panel's own, polled like the
  // others under its request id.
  const reply = deferred<unknown>();
  let snapshot: (requestId: string) => SharingProgress = () => ({ active: false });
  const fake = fakeClient({
    resolveSharingPreview: () => reply.promise,
    sharingProgress: () => snapshot(String(fake.lastCall("resolveSharingPreview")?.at(-1))),
  });
  const m = await mount(fake, undefined, { pollIntervalMs: POLL_MS });
  t.mock.timers.enable({ apis: ["setTimeout"] });
  await preparePull(m);
  snapshot = (requestId) => ({ active: true, operation: "pull_preview", stage: "planning", client_request_id: requestId });
  const resolving = m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "keep_both" });
  await poll(t, 2);
  m.sync();

  assert.match(String(fake.lastCall("resolveSharingPreview")?.at(-1)), REQUEST_ID);
  assert.equal(m.text("previewUpdatingText"), "Planning the changes");
  reply.resolve({ ok: true, ...pullPreview({ answers: { "unit:node:node-aa11": "keep_both" }, unresolved: [] }) });
  await resolving;
  assert.equal(postsOfType("state").at(-1)!.progressLine, null);
  m.close();
});

test("with the engine gone, the history last read stays, marked as not read now", async () => {
  // extension-006: an engine that is not connected says nothing of what the
  // origin holds, so the history is not called empty.
  let up = true;
  const fake = fakeClient();
  const m = await mount(fake, undefined, { clientProvider: async () => (up ? fake.client : undefined) });
  assert.ok(m.row("checkpoints", C_COMPLETE));
  up = false;
  await m.send({ type: "refresh" });

  assert.ok(m.row("checkpoints", C_COMPLETE), "the rows last read stay");
  assert.match(m.doc.querySelector(".sh-home-attention")!.textContent!, /disconnected/);
  assert.equal(m.text("draftError"), "The OpenPhysics engine is not connected.");
  await m.send({ type: "select_origin", originId: PERSONAL });
  assert.match(m.doc.querySelector(".sh-home-attention")!.textContent!, /disconnected/);
  m.close();
});

// ---- the preview by name, decisions first, comparison beside it, outcomes in place ----

const NAMES: Record<string, string> = {
  "node-aa11": "RAYCHAUDHURI",
  "node-ee55": "OLD_CONVENTION",
  "node-cc33": "ENERGY_CONDITION",
  "target-12cd": "Null congruence focusing",
};

/** A Pull preview as the daemon names it: each unit beside its display name,
 *  the incoming side by its checkpoint and collaborator. */
function namedPreview(over: Partial<SharingPreview> = {}): SharingPreview {
  const base = pullPreview();
  const named = (ref: SharingUnitRef | null) => (ref ? { ...ref, name: NAMES[ref.id] ?? ref.id } : null);
  return pullPreview({
    sides: [{ side: SIDE, origin_id: GROUP, checkpoint_id: C_COMPLETE, collaborator_name: "Ada" }],
    plan: {
      ...base.plan,
      removals: [{ family: "node", id: "node-ee55", decision: "kept_flagged", name: "OLD_CONVENTION" }],
      deletions: [{ family: "node", id: "node-gone", name: "GONE" }],
      renames: [],
      names: { "node:node-cc33": "ENERGY_CONDITION" },
    },
    choices: base.choices.map((choice) => ({
      ...choice,
      unit: named(choice.unit)!,
      contribution: named(choice.contribution),
      copies: [],
    })),
    ...over,
  });
}

/** The preview a resolution answers with, keep_both on RAYCHAUDHURI kept: its
 *  copy under the fresh identity and the name the plan gives it, and the
 *  `label:` choice that names it, raised by the answer. */
function keptBoth(answers: Record<string, string>, copyName = "RAYCHAUDHURI_FF66AB"): SharingPreview {
  const preview = namedPreview();
  const copy = { family: "node", id: "node-ff66", name: answers[`label:node:node-aa11@${SIDE}`] ?? copyName };
  return {
    ...preview,
    preview_id: `prev-kept-${Object.keys(answers).length}`,
    answers: { ...answers },
    choices: [
      {
        choice_id: `label:node:node-aa11@${SIDE}`,
        kind: "label",
        unit: copy,
        options: ["suffix"],
        selected: answers[`label:node:node-aa11@${SIDE}`] ?? "suffix",
        sources: [SIDE],
        contribution: { family: "goal", id: "target-12cd", name: "Null congruence focusing" },
        fields: ["label"],
        related: null,
        copies: [],
      },
      ...preview.choices.map((choice) =>
        choice.choice_id === "unit:node:node-aa11"
          ? { ...choice, selected: "keep_both", copies: answers["unit:node:node-aa11"] === "keep_both" ? [copy] : [] }
          : choice
      ),
    ],
    unresolved: [],
  };
}

test("every unit a preview names is shown by its name, its identity as the detail", async () => {
  const m = await mount(fakeClient({ previewSharingPull: () => ({ ok: true, ...namedPreview() }) }));
  await preparePull(m);
  await selectReview(m, "unit:node:node-aa11");
  const head = m.doc.getElementById("reviewTitle")!;
  const name = head.querySelector("[data-inspect-choice]")!;
  assert.equal(name.textContent, "RAYCHAUDHURI");
  assert.equal(name.getAttribute("title"), "node-aa11");
  const goal = head.querySelector('[data-inspect-ref][data-ref-id="target-12cd"]')!;
  assert.equal(goal.textContent, "Null congruence focusing");
  // A side by its collaborator and its checkpoint's label, the whole label as the tooltip.
  const side = (await selectReview(m, "unit:node:node-aa11")).querySelector(`[data-option="${SIDE}"]`)!.closest("label")!;
  assert.equal(side.querySelector(".sh-review-option-label")!.textContent, "Use Ada’s version");
  assert.equal(side.querySelector(".sh-review-option-label")!.getAttribute("title"), "Ada · Two-loop check (222222222222)");
  assert.equal(side.getAttribute("title"), SIDE);
  assert.deepEqual(m.planItems("removals"), ["OLD_CONVENTION: kept_flagged"]);
  assert.deepEqual(m.planItems("deletions"), ["GONE"]);
  assert.deepEqual(m.planItems("writes"), ["ENERGY_CONDITION"]);
  assert.doesNotMatch(m.text("previewZone"), /node-aa11|node-ee55|node-cc33|target-12cd|origin-3f9c/, "no identity is shown as the name");
  m.close();
});

test("a checkpoint id carries its label wherever the panel shows it", async () => {
  const m = await mount(fakeClient({
    previewSharingPush: () => PUSH_PREVIEW,
    sharingCheckpoint: (originId: string, checkpointId: string) => ({
      ...CHECKPOINTS.find((row) => row.checkpoint_id === checkpointId),
      origin_id: originId,
      manifest: { ...PUSH_PREVIEW.manifest, provenance: [{ source: C_COMPLETE, kind: "full", scope: [], units: [], order: 1 }] },
    }),
  }));
  // A provenance entry resolves its source to the checkpoint's label.
  await selectCheckpoint(m, C_COMPLETE);
  assert.match(m.doc.querySelector(".sh-home-detail-body")!.textContent!, /Reviewed in Pull Two-loop check/);
  // The Push's own checkpoint, by the label its note will carry.
  await m.send({ type: "push_preview", collaboratorName: "Ada", label: "Merged" });
  assert.match(m.text("pushPreview"), /^Push of Merged \(999999999999\)/);
  assert.match(m.text("pushPreview"), /Group calculations/);
  m.close();
});

test("the draft names each unit its dispositions record", async () => {
  const m = await mount(fakeClient({
    sharingDraft: (originId: string) => draftOf(originId, {
      pending_sources: [{
        pending_source_id: "psrc-named",
        source: C_COMPLETE,
        kind: "full",
        scope: [],
        revisit: false,
        research_published: false,
        considered_at: "2026-09-27T10:31:00Z",
        units: [{
          family: "goal", id: "target-12cd", name: "Null congruence focusing", disposition: "retained",
          substitutions: [{ family: "node", from: "node-aa11", to: "node-bb22", from_name: "RAYCHAUDHURI", to_name: "RAYCHAUDHURI_BB22C3" }],
          removals: [{ family: "node", id: "node-ee55", decision: "deleted", name: "OLD_CONVENTION" }],
        }],
      }],
    }),
  }));
  const detail = m.row("pendingSources", "psrc-named")!.querySelector(".op-row-detail")!.textContent!;
  assert.match(detail, /goal Null congruence focusing: retained/);
  assert.match(detail, /node RAYCHAUDHURI → RAYCHAUDHURI_BB22C3/);
  assert.match(detail, /node OLD_CONVENTION: deleted/);
  assert.doesNotMatch(detail, /node-aa11|target-12cd/);
  m.close();
});

/** Whether `first` comes before `second` in the document. */
function before(first: Element, second: Element): boolean {
  return !!(first.compareDocumentPosition(second) & 4);
}

test("the review places warnings above choices, evidence above the decision dock, and Apply below", async () => {
  const m = await mount(fakeClient({ previewSharingPull: () => ({ ok: true, ...namedPreview() }) }));
  await preparePull(m);
  const at = (selector: string) => m.doc.querySelector(selector)!;
  assert.ok(before(at("#previewTitle"), at("#agentsWarning")));
  assert.ok(before(at("#agentsWarning"), at("#choices")));
  assert.ok(before(at("#choices"), at("#applyPreview")));
  assert.ok(before(at("#reviewEvidence"), at("#reviewDecision")));
  assert.ok(before(at("#reviewDecision"), at("#previewSummary")));
  assert.ok(before(at("#previewSummary"), at("#discardPreview")));
  const summary = at("#previewSummary") as HTMLDetailsElement;
  assert.equal(summary.open, false, "the summary is collapsed");
  const changes = at("#reviewPlanChanges") as HTMLElement;
  assert.ok(before(changes, summary), "the names of writes and deletions are visible above the summary");
  assert.equal(changes.hidden, false);
  assert.equal(changes.querySelector('[data-plan="writes"] > ul > li')!.textContent, "ENERGY_CONDITION");
  assert.equal(changes.querySelector('[data-plan="deletions"] > ul > li')!.textContent, "GONE");
  for (const part of ["#previewBasics", "#revisitControl", "#previewFacts"]) {
    assert.ok(summary.contains(at(part)), `${part} is part of the summary`);
  }
  assert.match(m.text("previewBasics"), /^Base111111111111ScopeResearch onlyWhen reviews differHigher trust/);
  // Each section collapsed, with its count.
  const removals = at('#previewFacts [data-plan="removals"]') as HTMLDetailsElement;
  assert.equal(removals.open, false);
  assert.equal(m.planHeading("removals"), "Removals (1)");
  m.close();
});

test("the unresolved choices come first, and an answer moves no choice above it", async () => {
  // The daemon's order: the resolved ones before the open one.
  const named = namedPreview();
  const order = ["removal:node:node-ee55", "label:node:node-cc33", "unit:node:node-aa11"];
  const offered = { ...named, choices: order.map((id) => named.choices.find((choice) => choice.choice_id === id)!) };
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...offered }),
    resolveSharingPreview: (_o: string, _p: string, _i: string, answers: Record<string, string>) => {
      const kept = keptBoth(answers);
      // The daemon lists the raised choice last of all.
      return { ok: true, ...kept, choices: [...kept.choices.slice(1), kept.choices[0]] };
    },
  }));
  await preparePull(m);
  const shown = () => [...m.doc.querySelectorAll("#choices [data-choice-id]")].map((node) => node.getAttribute("data-choice-id"));
  assert.deepEqual(shown(), ["unit:node:node-aa11", "removal:node:node-ee55", "label:node:node-cc33"]);
  await answerKeepBoth(m);
  assert.deepEqual(shown(), [
    "unit:node:node-aa11",
    `label:node:node-aa11@${SIDE}`,
    "removal:node:node-ee55",
    "label:node:node-cc33",
  ], "the answered choice stays first, and the choice it raised is directly beneath it");
  // The summary that changed lies below the choices.
  assert.ok(before(m.doc.getElementById("choices")!, m.doc.getElementById("previewFacts")!));
  m.close();
});

test("a keep-both says what the two copies are called, a node's copy by an editable name", async () => {
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    resolveSharingPreview: (_o: string, _p: string, _i: string, answers: Record<string, string>) => ({ ok: true, ...keptBoth(answers) }),
  }));
  await preparePull(m);
  assert.equal(m.doc.querySelector("#reviewTitle [data-kept-both]"), null);
  await answerKeepBoth(m);
  const said = m.doc.querySelector("#reviewTitle [data-kept-both]")!;
  assert.equal(said.textContent, "Your RAYCHAUDHURI keeps its name; the incoming copy is RAYCHAUDHURI_FF66AB.");
  // The fresh copy opens the label question for its own identity.
  const copyName = [...said.querySelectorAll("[data-inspect-ref]")].find((node) => node.textContent === "RAYCHAUDHURI_FF66AB") as HTMLButtonElement;
  assert.equal(copyName.getAttribute("title"), "node-ff66");
  copyName.click();
  await m.forward();
  assert.equal(m.fake.lastCall("sharingPreviewChoice")?.at(-1), `label:node:node-aa11@${SIDE}`);
  const shown = inspector(m);
  assert.equal(shown.text("inspectionTitle"), "RAYCHAUDHURI_FF66AB");
  const field = (await selectReview(m, `label:node:node-aa11@${SIDE}`)).querySelector("input[data-label-answer]") as HTMLInputElement;
  assert.equal(field.value, "RAYCHAUDHURI_FF66AB", "the field holds the plan's default");
  field.value = "RAYCHAUDHURI_ADA";
  field.dispatchEvent(new m.doc.defaultView!.Event("change"));
  assert.deepEqual(m.posted.at(-1), { type: "answer", choiceId: `label:node:node-aa11@${SIDE}`, answer: "RAYCHAUDHURI_ADA" });
  await m.forward();
  shown.sync();
  assert.equal(shown.text("inspectionTitle"), "RAYCHAUDHURI_ADA");
  assert.equal(shown.text("inspectionDetail"), "node-ff66");
  await selectReview(m, "unit:node:node-aa11");
  assert.equal(
    m.doc.querySelector("#reviewTitle [data-kept-both]")!.textContent,
    "Your RAYCHAUDHURI keeps its name; the incoming copy is RAYCHAUDHURI_ADA."
  );
  shown.close();
  m.close();
});

test("a file's keep-both names the copy by its deterministic rename, as it will land", async () => {
  const fileChoice: SharingChoice = {
    choice_id: 'unit:research_file:[{"kind":"project"},"write-up/focusing.tex"]',
    kind: "alternatives",
    unit: { family: "research_file", id: '[{"kind":"project"},"write-up/focusing.tex"]', name: "write-up/focusing.tex" },
    options: ["workspace", SIDE, "keep_both"],
    selected: "keep_both",
    sources: [SIDE],
    contribution: null,
    fields: ["object"],
    related: null,
    copies: [{ family: "research_file", id: '[{"kind":"project"},"write-up/focusing_22222222.tex"]', name: "write-up/focusing_22222222.tex" }],
  };
  const m = await mount(fakeClient({ previewSharingPull: () => ({ ok: true, ...namedPreview({ choices: [fileChoice], unresolved: [] }) }) }));
  await preparePull(m);
  assert.equal(
    m.doc.querySelector("#reviewTitle [data-kept-both]")!.textContent,
    "Your write-up/focusing.tex keeps its name; the incoming copy is write-up/focusing_22222222.tex."
  );
  assert.equal(m.doc.querySelector("#reviewDecision input[data-label-answer]"), null, "a file's rename is not the user's to type");
  m.close();
});

test("a Pull's summary says by name which of the reader's units each rename and substitution renames or continues", async () => {
  const preview = namedPreview({
    plan: {
      ...namedPreview().plan,
      label_renames: { "node:node-5768": "RAYCHAUDHURI_5768AE" },
      renames: [{ family: "node", id: "node-5768", from: "RAYCHAUDHURI", to: "RAYCHAUDHURI_5768AE", holder: { family: "node", id: "node-922c", name: "RAYCHAUDHURI" } }],
      substitutions: [
        { family: "node", from: "node-922c", to: "node-5768", from_name: "RAYCHAUDHURI", to_name: "RAYCHAUDHURI_5768AE", continues: false },
        { family: "node", from: "node-a0f6", to: "node-922c", from_name: "RAYCHAUDHURI_A0F6A1", to_name: "RAYCHAUDHURI", continues: true },
      ],
    },
  });
  const m = await mount(fakeClient({ previewSharingPull: () => ({ ok: true, ...preview }) }));
  await preparePull(m);
  assert.deepEqual(m.planItems("label_renames"), [
    "RAYCHAUDHURI from Ada · Two-loop check (222222222222) arrives as RAYCHAUDHURI_5768AE; your RAYCHAUDHURI keeps its name.",
  ]);
  assert.deepEqual(m.planItems("substitutions"), [
    "RAYCHAUDHURI from Ada · Two-loop check (222222222222) arrives as RAYCHAUDHURI_5768AE.",
    "RAYCHAUDHURI_A0F6A1 from Ada · Two-loop check (222222222222) continues your RAYCHAUDHURI.",
  ]);
  // The side's unit by its own identity in its checkpoint; the reader's by the plan's.
  const continued = m.doc.querySelectorAll('#previewFacts [data-plan="substitutions"] [data-continues="true"] button');
  assert.deepEqual([...continued].map((node) => [node.textContent, node.getAttribute("title")]),
    [["RAYCHAUDHURI_A0F6A1", "node-a0f6"], ["RAYCHAUDHURI", "node-922c"]]);
  assert.ok(continued[0].hasAttribute("data-ref-published"));
  (continued[0] as HTMLButtonElement).click();
  await m.forward();
  assert.deepEqual(m.fake.lastCall("sharingPreviewUnit")?.slice(1), [GROUP, "pull", preview.preview_id, "node", "node-a0f6", true]);
  m.close();
});

test("a choice between versions opens beside the panel as a comparison: what differs marked by word, what agrees folded", async () => {
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    sharingPreviewChoice: (_origin: string, _op: string, preview_id: string) => ({ preview_id, checkpoint_id: C_COMPLETE, sides: [
      { side: "workspace", role: "Selected record", family: "node", id: "node-aa11", shape: "unit",
        content: { label: "RAYCHAUDHURI", content: "dθ/dλ = −θ²/2 − σ² − R_ab k^a k^b", created_at: "2026-09-27T10:00:00Z" } },
      { side: SIDE, role: "Selected record", family: "node", id: "node-aa11", shape: "unit",
        content: { label: "RAYCHAUDHURI", content: "dθ/dλ = −θ²/2 − σ² − 8πG T_ab k^a k^b", created_at: "2026-09-27T10:00:00Z" } },
    ] }),
  }));
  await preparePull(m);
  (m.doc.querySelector("#reviewTitle [data-inspect-choice]") as HTMLButtonElement).click();
  await m.forward();
  const shown = inspector(m);
  assert.equal(shown.args[2], vscode.ViewColumn.Beside);
  assert.equal(shown.text("inspectionTitle"), "RAYCHAUDHURI");
  assert.deepEqual([...shown.doc.querySelectorAll("#inspectedContent h3")].map((node) => node.textContent),
    ["workspace · Selected record", "Ada · Two-loop check (222222222222) · Selected record"]);
  const content = shown.doc.querySelector('[data-differing="content"]')!;
  assert.deepEqual([...content.querySelectorAll("del")].map((node) => node.textContent), ["R_ab"]);
  assert.deepEqual([...content.querySelectorAll("ins")].map((node) => node.textContent), ["8πG T_ab"]);
  assert.equal(shown.doc.querySelector('[data-differing="label"]'), null);
  const agreeing = shown.doc.querySelector("[data-agreeing]") as HTMLDetailsElement;
  assert.equal(agreeing.open, false, "the fields that agree are folded away");
  assert.equal(agreeing.querySelector("summary")!.textContent, "2 fields agree");
  assert.deepEqual([...agreeing.querySelectorAll("[data-agreeing-field]")].map((node) => node.getAttribute("data-agreeing-field")), ["label", "created_at"]);
  shown.close();
  m.close();
});

test("a text file's versions compare by content, any other file's by size and hash", async () => {
  const fileSide = (side: string, over: Record<string, unknown>) => ({
    side, role: "Selected record", family: "research_file", id: '[{"kind":"project"},"write-up/focusing.tex"]', shape: "file" as const,
    content: { anchor: { kind: "project" }, path: "write-up/focusing.tex", ...over },
  });
  let sides = [
    fileSide("workspace", { object: "a".repeat(64), size: 15, encoding: "utf-8", data: "\\section{A}\nours\n" }),
    fileSide(SIDE, { object: "b".repeat(64), size: 17, encoding: "utf-8", data: "\\section{A}\ntheirs\n" }),
  ];
  const m = await mount(fakeClient({
    sharingPreviewChoice: (_origin: string, _op: string, preview_id: string) => ({ preview_id, checkpoint_id: C_COMPLETE, sides }),
  }));
  await preparePull(m);
  await m.send({ type: "inspect_choice", previewId: m.previewId(), choiceId: "unit:node:node-aa11" });
  let shown = inspector(m);
  const data = shown.doc.querySelector('[data-differing="data"]')!;
  assert.deepEqual([...data.querySelectorAll("del")].map((node) => node.textContent), ["ours"]);
  assert.deepEqual([...data.querySelectorAll("ins")].map((node) => node.textContent), ["theirs"]);
  shown.close();

  sides = [
    fileSide("workspace", { object: "a".repeat(64), size: 2048 }),
    fileSide(SIDE, { object: "b".repeat(64), size: 4, encoding: "base64", data: "AAAA" }),
  ];
  await m.send({ type: "discard_preview" });
  await preparePull(m);
  await m.send({ type: "inspect_choice", previewId: m.previewId(), choiceId: "unit:node:node-aa11" });
  shown = inspector(m);
  assert.equal(shown.doc.querySelector('[data-differing="data"]'), null, "no bytes are compared as text");
  assert.ok(shown.doc.querySelector('[data-differing="size"]'));
  assert.ok(shown.doc.querySelector('[data-differing="object"]'));
  shown.close();
  m.close();
});

test("the inspection is reused from one name to the next, and closing it returns the focus to the name that opened it", async () => {
  const m = await mount(fakeClient({ previewSharingPull: () => ({ ok: true, ...namedPreview() }) }));
  await preparePull(m);
  (m.doc.querySelector("#reviewTitle [data-inspect-choice]") as HTMLButtonElement).click();
  await m.forward();
  // Another name: the Goal a choice is covered by.
  await selectReview(m, "removal:node:node-ee55");
  const goal = m.doc.querySelector('#reviewTitle [data-inspect-ref][data-ref-id="target-12cd"]') as HTMLButtonElement;
  goal.click();
  assert.deepEqual(m.posted.at(-1), { type: "inspect_ref", previewId: m.previewId(), actionToken: m.posted.at(-1)!.actionToken, family: "goal", id: "target-12cd", name: "Null congruence focusing" });
  await m.forward();
  assert.deepEqual(m.fake.lastCall("sharingPreviewUnit")?.slice(1), [GROUP, "pull", m.previewId(), "goal", "target-12cd", false]);
  const opened = recorded.webviewPanelArgs.filter((args) => args[0] === "openphysicsSharingInspection");
  assert.equal(opened.length, 1, "one inspection view, reused");
  const shown = inspector(m);
  assert.equal(shown.text("inspectionTitle"), "Null congruence focusing");
  assert.equal(shown.text("inspectionDetail"), "target-12cd");

  const sharing = recorded.webviewPanels[0];
  const reveals = sharing.__reveals;
  (shown.doc.getElementById("closeInspection") as HTMLButtonElement).click();
  await shown.forward();
  assert.equal(shown.view.__disposed, true);
  assert.equal(sharing.__reveals, reveals + 1, "the Sharing panel takes the focus back");
  const focused = m.doc.activeElement!;
  assert.equal(focused.getAttribute("data-ref-id"), "target-12cd", "the name that opened it has the focus");
  assert.ok(m.doc.getElementById("reviewTitle")!.contains(focused));
  assert.equal(m.doc.getElementById("heldPreview")!.hidden, false, "the preview kept its place");
  shown.close();
  m.close();
});

test("every name in a preview, the Diff and a contents listing opens its inspection", async () => {
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    sharingDiff: () => ({ left: "workspace", right: SIDE, database_modified: false, database_warning: null, families: {
      node: { coverage: "compared", added: [{ family: "node", id: "node-cc33", name: "C" }], removed: [], changed: [] },
    } }),
    sharingContents: (origin_id: string, checkpoint_id: string) => ({ origin_id, checkpoint_id, database_modified: false, database_warning: null,
      units: [{ family: "node", id: "node-aa11", shape: "unit", name: "RAYCHAUDHURI", related: [] }] }),
  }));
  await preparePull(m);
  // A name in the summary.
  (m.doc.querySelector('#reviewPlanChanges [data-plan="deletions"] [data-inspect-ref]') as HTMLButtonElement).click();
  await m.forward();
  assert.deepEqual(m.fake.lastCall("sharingPreviewUnit")?.slice(1), [GROUP, "pull", m.previewId(), "node", "node-gone", false]);
  assert.equal(inspector(m).text("inspectionTitle"), "GONE");
  // Open the Diff, read a unit that only B holds and inspect that version.
  await m.send({type: "discard_preview"});
  await m.send({type: "diff", checkpoint: C_COMPLETE});
  m.doc.querySelector<HTMLButtonElement>('.sh-diff-unit[data-id="node-cc33"]')!.click();
  await m.forward();
  const version = m.doc.querySelector<HTMLButtonElement>('#diffZone [data-inspect-id="node-cc33"]')!;
  assert.equal(version.dataset.inspectSide, SIDE);
  version.click();
  await m.forward();
  assert.deepEqual(m.fake.lastCall("sharingUnit")?.slice(1, 5), [GROUP, C_COMPLETE, "node", "node-cc33"]);
  // A name in a contents listing.
  await m.send({ type: "browse", checkpoint: C_COMPLETE });
  const listing = inspector(m);
  const row = listing.doc.querySelector('#contentsList [data-inspect-id="node-aa11"]') as HTMLButtonElement;
  assert.equal(row.textContent, "RAYCHAUDHURI");
  const browser = listing.doc.querySelector<HTMLDetailsElement>("#contentsBrowser")!;
  assert.equal(browser.open, true);
  row.click();
  await listing.forward();
  assert.deepEqual(m.fake.lastCall("sharingUnit")?.slice(1, 5), [GROUP, C_COMPLETE, "node", "node-aa11"]);
  assert.equal(listing.text("inspectionTitle"), "RAYCHAUDHURI");
  assert.equal(browser.open, true);
  listing.close();
  m.close();
});

test("an action's outcome shows beside the control that started it, brought into view", async () => {
  const m = await mount(fakeClient({ applySharingPull: () => APPLIED }));
  const into: Array<[string, unknown]> = [];
  (m.doc.defaultView!.HTMLElement.prototype as unknown as { scrollIntoView: (options: unknown) => void }).scrollIntoView =
    function (this: HTMLElement, options: unknown) { into.push([this.getAttribute("data-outcome") ?? this.id, JSON.parse(JSON.stringify(options))]); };
  await preparePull(m);
  await answerKeepBoth(m);
  await m.send({ type: "apply" });
  const outcome = m.doc.querySelector('[data-outcome="preview"]') as HTMLElement;
  assert.equal(outcome.hidden, false);
  assert.ok(before(m.doc.getElementById("heldPreview")!, outcome) && m.doc.getElementById("previewZone")!.contains(outcome));
  assert.deepEqual(into.filter(([where]) => where === "preview"), [["preview", { block: "nearest" }]]);
  assert.equal(m.doc.getElementById("noticeLine")!.hidden, true, "the banner carries nothing a zone below produced");
  m.close();
});

test("an outcome clears on its zone's next action, and on an update that replaces what it named", async () => {
  let draft = draftOf(GROUP);
  const m = await mount(fakeClient({
    sharingDraft: () => draft,
    previewSharingPush: () => PUSH_PREVIEW,
    confirmSharingPush: () => PUSHED,
    applySharingPull: () => APPLIED,
    selectSharingScope: () => ({ ok: false, errors: [{ message: "A Push attempt of this origin is in flight." }] }),
  }));
  // The Push's outcome stays while the draft is the one it left.
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  assert.equal(m.outcome("push"), "Pushed 999999999999");
  await m.fire("sharing_draft_changed");
  assert.equal(m.outcome("push"), "Pushed 999999999999");
  draft = draftOf(GROUP, { updated_at: "2026-09-28T09:00:00Z" });
  await m.fire("sharing_draft_changed");
  assert.equal(m.outcome("push"), "", "a draft written since replaces what the Push named");
  assert.equal(m.doc.getElementById("pushResult")!.hidden, true);

  // The applied Pull's outcome gives way to the preview zone's next action.
  await preparePull(m);
  await answerKeepBoth(m);
  await m.send({ type: "apply" });
  assert.match(m.outcome("preview"), /applied/);
  await preparePull(m);
  assert.equal(m.outcome("preview"), "");

  // A refused scope is said until the next scope action.
  await m.send({ type: "set_scope", scope: [] });
  assert.equal(m.outcome("draft"), "A Push attempt of this origin is in flight.");
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  assert.equal(m.outcome("draft"), "A Push attempt of this origin is in flight.", "another zone's action leaves it");
  m.close();
});

test("an inspection compares the versions of the unit its choice decides, and shows another record it names beside them", async () => {
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    sharingPreviewChoice: (_origin: string, _op: string, preview_id: string) => ({ preview_id, checkpoint_id: C_COMPLETE, sides: [
      { side: "workspace", role: "Selected record", family: "node", id: "node-aa11", shape: "unit", content: { label: "RAYCHAUDHURI", content: "ours" } },
      { side: SIDE, role: "Selected record", family: "node", id: "node-aa11", shape: "unit", content: { label: "RAYCHAUDHURI", content: "theirs" } },
      { side: "workspace", role: "Required support", family: "node", id: "node-a0", shape: "unit", content: null },
      { side: SIDE, role: "Required support", family: "node", id: "node-a0", shape: "unit", content: { label: "SHEAR", content: "σ" } },
    ] }),
  }));
  await preparePull(m);
  await m.send({ type: "inspect_choice", previewId: m.previewId(), choiceId: "unit:node:node-aa11" });
  const shown = inspector(m);
  assert.ok(shown.doc.querySelector('[data-differing="content"]'));
  assert.doesNotMatch(shown.doc.querySelector('[data-differing="content"]')!.textContent!, /σ/, "the required unit is no version of it");
  const others = shown.doc.querySelector("[data-others]")!;
  assert.deepEqual([...others.querySelectorAll("h3")].map((node) => node.textContent),
    ["workspace · Required support", "Ada · Two-loop check (222222222222) · Required support"]);
  assert.match(others.textContent!, /Absent from this side\./);
  assert.match(others.textContent!, /SHEAR/);
  shown.close();
  m.close();
});

test("while an answer resolves nothing above the choices comes or goes, and the updating line stands below them", async () => {
  let complete!: (value: unknown) => void;
  const conflicted = namedPreview({ plan: { ...namedPreview().plan, conflicts: [["removal:node:node-ee55"]] } });
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...conflicted }),
    resolveSharingPreview: () => new Promise((resolve) => { complete = resolve; }),
  }));
  await preparePull(m);
  const choices = m.doc.getElementById("choices")!;
  const above = () => [...m.doc.querySelectorAll("#previewZone *")]
    .filter((node) => before(node, choices) && !node.contains(choices))
    .map((node) => [node.id || node.tagName, (node as HTMLElement).hidden]);
  const shown = above();
  assert.ok(m.doc.querySelector("#conflicts [data-conflicts]"));
  const answering = m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "workspace" });
  await new Promise((resolve) => setImmediate(resolve));
  m.sync();
  assert.equal(m.doc.querySelector("#conflicts [data-conflicts]"), null, "stale plan conflicts are removed from the dock");
  assert.deepEqual(above(), shown);
  const updating = m.doc.getElementById("previewUpdating")!;
  assert.equal(updating.hidden, false);
  assert.ok(before(choices, updating), "the updating line stands below the choices");
  complete({ ok: true, ...conflicted, preview_id: "prev-answered", unresolved: [] });
  await answering;
  m.close();
});

// ---- names that open, typed names that stay, comparisons that follow the preview ----

test("the reader's unit that keeps a label opens its inspection from the rename naming it, each name set apart", async () => {
  const preview = namedPreview({
    plan: {
      ...namedPreview().plan,
      label_renames: { "node:node-5768": "X_5768AE" },
      renames: [{ family: "node", id: "node-5768", from: "X", to: "X_5768AE", held: false, holder: { family: "node", id: "node-922c", name: "X" } }],
    },
  });
  const m = await mount(fakeClient({ previewSharingPull: () => ({ ok: true, ...preview }) }));
  await preparePull(m);
  assert.deepEqual(m.planItems("label_renames"), ["X from Ada · Two-loop check (222222222222) arrives as X_5768AE; your X keeps its name."]);
  const item = m.doc.querySelector('#previewFacts [data-plan="label_renames"] [data-rename]')!;
  const holder = item.querySelector('[data-inspect-ref][data-ref-id="node-922c"]') as HTMLButtonElement;
  assert.equal(holder.textContent, "X");
  holder.click();
  assert.deepEqual(m.posted.at(-1), { type: "inspect_ref", previewId: m.previewId(), actionToken: m.posted.at(-1)!.actionToken, family: "node", id: "node-922c", name: "X" });
  // Each name inserted is isolated from the direction of the sentence around it.
  assert.deepEqual([...item.querySelectorAll(":scope > bdi")].map((node) => node.textContent),
    ["X", "Ada · Two-loop check (222222222222)", "X_5768AE", "X"]);
  m.close();
});

test("text typed in a copy's name field survives a checkpoint that arrives and a note label that changes", async () => {
  let rows = CHECKPOINTS;
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    resolveSharingPreview: (_o: string, _p: string, _i: string, answers: Record<string, string>) => ({ ok: true, ...keptBoth(answers) }),
    sharingCheckpoints: (originId: string) => ({ origin_id: originId, checkpoints: originId === GROUP ? rows : [] }),
  }));
  await preparePull(m);
  await answerKeepBoth(m);
  await selectReview(m, `label:node:node-aa11@${SIDE}`);
  const field = () => m.doc.getElementById("reviewDecision")!.querySelector("input[data-label-answer]") as HTMLInputElement;
  field().focus();
  field().value = "RAYCHAUDHURI_HALF_TYP";
  field().setSelectionRange(5, 9);
  const sent = m.posted.length;
  const typedIn = field();
  rows = [...CHECKPOINTS, { ...CHECKPOINTS[1], checkpoint_id: hex("6"), note: { ...NO_NOTE, label: "Arrived" } }];
  await m.fire("sharing_checkpoints_changed");
  rows = rows.map((row) => (row.checkpoint_id === C_COMPLETE ? { ...row, note: { ...row.note, label: "Renamed" } } : row));
  await m.fire("sharing_checkpoints_changed");
  assert.equal(field(), typedIn, "the unrelated labels leave the copy-name field in place");
  assert.equal(field().value, "RAYCHAUDHURI_HALF_TYP");
  assert.equal(m.doc.activeElement, field());
  assert.deepEqual([field().selectionStart, field().selectionEnd], [5, 9]);
  assert.equal(m.posted.length, sent, "nothing typed is sent while the field is being typed in");
  // Leaving the field answers with what was typed.
  field().blur();
  assert.deepEqual(m.posted.at(-1), { type: "answer", choiceId: `label:node:node-aa11@${SIDE}`, answer: "RAYCHAUDHURI_HALF_TYP" });
  m.close();
});

test("a scroll the user makes while an answer resolves stands, and what a render brings above the answered choice is scrolled back", async () => {
  const reply = deferred<unknown>();
  const conflicted = namedPreview({ plan: { ...namedPreview().plan, conflicts: [["removal:node:node-ee55"]] } });
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    resolveSharingPreview: () => reply.promise,
  }));
  // A layout double: each choice row stands 40px below the one before, below
  // the conflicts block's 50px where it shows, and the page is scrolled by `offset`.
  const win = m.doc.defaultView! as unknown as Record<string, any>;
  let offset = 0;
  const scrolled: number[] = [];
  win.scrollBy = (_x: number, y: number) => { scrolled.push(y); offset += y; };
  win.HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
    const rows = [...m.doc.querySelectorAll("#choices > [data-choice-id]")];
    const above = m.doc.querySelector("#conflicts [data-conflicts]") ? 50 : 0;
    return { top: 200 + above + 40 * Math.max(rows.indexOf(this), 0) - offset } as DOMRect;
  };
  await preparePull(m);
  ((await selectReview(m, "removal:node:node-ee55")).querySelector('input[data-option="deleted"]') as HTMLInputElement).click();
  const answering = m.forward();
  await new Promise((resolve) => setImmediate(resolve));
  m.sync();
  offset += 300;
  m.sync();
  assert.deepEqual(scrolled, [], "the user's scroll stands through a render while the answer resolves");
  reply.resolve({ ok: true, ...conflicted, preview_id: "prev-answered", answers: { "removal:node:node-ee55": "deleted" } });
  await answering;
  assert.deepEqual(scrolled, [50], "the warning that came above the answered choice is scrolled back, and nothing more");
  m.close();
});

test("each origin keeps its outcomes while another is shown, and shows again those that still describe it", async () => {
  const applying = deferred<unknown>();
  let draft = draftOf(GROUP);
  const m = await mount(fakeClient({
    sharingOrigins: () => FOCUS_ORIGINS,
    sharingDraft: (originId: string) => (originId === GROUP ? draft : draftOf(originId)),
    applySharingPull: () => applying.promise,
    previewSharingPush: () => PUSH_PREVIEW,
    confirmSharingPush: () => PUSHED,
  }));
  await m.send({ type: "push_preview", collaboratorName: "Ada" });
  await m.send({ type: "push_confirm", attemptId: "push-9c1d" });
  assert.equal(m.outcome("push"), "Pushed 999999999999");
  // An apply refused while a focus on another origin waited.
  await preparePull(m);
  await answerKeepBoth(m);
  const applied = m.send({ type: "apply" });
  await new Promise((resolve) => setImmediate(resolve));
  await m.panel.open({ originId: PERSONAL });
  applying.resolve({ ok: false, errors: [{ message: "The install could not stage write-up/x.tex." }] });
  await applied;
  assert.equal(postsOfType("state").at(-1)!.selected, PERSONAL);
  assert.equal(m.outcome("preview"), "");
  assert.equal(m.outcome("push"), "");

  await m.send({ type: "select_origin", originId: GROUP });
  assert.equal(m.outcome("preview"), "The install could not stage write-up/x.tex.");
  assert.equal(m.outcome("push"), "Pushed 999999999999", "the draft is still the one the Push left");

  // A draft written while the other origin was shown: the Push's outcome no
  // longer describes it, and the refusal, stamped by nothing, stays.
  await m.send({ type: "select_origin", originId: PERSONAL });
  draft = draftOf(GROUP, { updated_at: "2026-09-28T09:00:00Z" });
  await m.send({ type: "select_origin", originId: GROUP });
  assert.equal(m.outcome("push"), "");
  assert.equal(m.outcome("preview"), "The install could not stage write-up/x.tex.");
  m.close();
});

test("a unit's inspection records what it is about and a reload reopens it there; a choice's comparison records nothing", async () => {
  const subjects: unknown[] = [];
  const m = await mount(
    fakeClient({
      previewSharingPull: () => ({ ok: true, ...namedPreview() }),
      sharingPreviewChoice: (_origin: string, _op: string, preview_id: string) => ({ preview_id, checkpoint_id: C_COMPLETE, sides: [] }),
    }),
    undefined,
    { rememberInspection: (subject) => subjects.push(subject) }
  );
  await preparePull(m);
  await m.send({ type: "inspect_unit", checkpoint: C_COMPLETE, family: "node", id: "node-cc33", name: "ENERGY_CONDITION" });
  const unit = { kind: "unit", originId: GROUP, checkpoint: C_COMPLETE, family: "node", id: "node-cc33", name: "ENERGY_CONDITION" };
  assert.deepEqual(subjects.at(-1), unit);
  await m.send({ type: "inspect_choice", previewId: m.previewId(), choiceId: "unit:node:node-aa11" });
  assert.equal(subjects.at(-1), undefined, "a choice's comparison is of a preview a reload does not keep");
  m.close();

  // After the reload: the panel reopens the inspection on its unit.
  const n = await mount();
  await n.panel.reopenInspection(unit as Parameters<SharingPanel["reopenInspection"]>[0]);
  assert.deepEqual(n.fake.lastCall("sharingUnit")?.slice(1, 5), [GROUP, C_COMPLETE, "node", "node-cc33"]);
  assert.deepEqual(n.fake.lastCall("sharingWorkspaceUnit")?.slice(1, 3), ["node", "node-cc33"]);
  const shown = inspector(n);
  assert.equal(shown.text("inspectionTitle"), "ENERGY_CONDITION");
  // One about nothing a reload keeps closes.
  await n.panel.reopenInspection(undefined);
  assert.equal(shown.view.__disposed, true);
  shown.close();
  n.close();
});

test("a unit of the reader's the result relabels is named as it stands, and its choice and the summary say what it becomes", async () => {
  const relabel: SharingChoice = {
    choice_id: "field:node:node-aa11:label",
    kind: "field",
    unit: { family: "node", id: "node-aa11", name: "Z", becomes: "Z_4EDAEE" },
    options: ["workspace", SIDE],
    selected: SIDE,
    sources: [SIDE],
    contribution: null,
    fields: ["label"],
    related: null,
    copies: [],
  };
  const label: SharingChoice = {
    ...pullPreview().choices[2],
    unit: { family: "node", id: "node-cc33", name: "C", becomes: "C_2" },
    copies: [],
  };
  const preview = namedPreview({
    choices: [relabel, label],
    unresolved: [],
    plan: {
      ...namedPreview().plan,
      renames: [{ family: "node", id: "node-aa11", from: "Z", to: "Z_4EDAEE", held: true, holder: null }],
    },
  });
  const m = await mount(fakeClient({ previewSharingPull: () => ({ ok: true, ...preview }) }));
  await preparePull(m);
  await selectReview(m, relabel.choice_id);
  const row = m.doc.getElementById("reviewTitle")!;
  assert.equal(row.querySelector("[data-inspect-choice]")!.textContent, "Z");
  assert.equal(row.querySelector("[data-becomes]")!.textContent, "Your Z becomes Z_4EDAEE.");
  assert.deepEqual(m.planItems("label_renames"), ["Your Z becomes Z_4EDAEE."]);
  const named = [...m.doc.querySelectorAll('#previewFacts [data-plan="label_renames"] [data-inspect-ref]')];
  assert.deepEqual(named.map((node) => node.getAttribute("data-ref-id")), ["node-aa11", "node-aa11"]);
  // A name field holds the label the result gives the unit.
  assert.equal(((await selectReview(m, label.choice_id)).querySelector("input[data-label-answer]") as HTMLInputElement).value, "C_2");
  m.close();
});

test("a record's references are named in its comparison, each opening the unit it names", async () => {
  const goal = { field: "target", family: "goal", id: "target-12cd", name: "Null congruence focusing" };
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    sharingPreviewChoice: (_origin: string, _op: string, preview_id: string) => ({ preview_id, checkpoint_id: C_COMPLETE, sides: [
      { side: "workspace", role: "Selected record", family: "node", id: "node-aa11", shape: "unit",
        content: { label: "RAYCHAUDHURI", content: "ours", dependencies: ["node-cc33"], target: "target-12cd" },
        references: [{ field: "dependencies", family: "node", id: "node-cc33", name: "ENERGY_CONDITION" }, goal] },
      { side: SIDE, role: "Selected record", family: "node", id: "node-aa11", shape: "unit",
        content: { label: "RAYCHAUDHURI", content: "theirs", dependencies: ["node-ee55"], target: "target-12cd" },
        references: [{ field: "dependencies", family: "node", id: "node-ee55", name: "OLD_CONVENTION" }, goal] },
    ] }),
  }));
  await preparePull(m);
  await m.send({ type: "inspect_choice", previewId: m.previewId(), choiceId: "unit:node:node-aa11" });
  const shown = inspector(m);
  const dependencies = shown.doc.querySelector('[data-undecided-field="dependencies"]')!;
  assert.deepEqual([...dependencies.querySelectorAll("del [data-inspect-id]")].map((node) => node.textContent), ["ENERGY_CONDITION"]);
  assert.deepEqual([...dependencies.querySelectorAll("ins [data-inspect-id]")].map((node) => node.textContent), ["OLD_CONVENTION"]);
  assert.doesNotMatch(dependencies.textContent!, /node-cc33|node-ee55/);
  const target = shown.doc.querySelector('[data-agreeing-field="target"] [data-inspect-id="target-12cd"]') as HTMLButtonElement;
  assert.equal(target.textContent, "Null congruence focusing");
  assert.equal(target.getAttribute("title"), "target-12cd");
  target.click();
  assert.deepEqual(shown.posted.at(-1), {
    type: "inspect_preview_ref", generation: Number(target.dataset.generation), published: false, previewId: m.previewId(), family: "goal", id: "target-12cd", name: "Null congruence focusing",
  });
  await shown.forward();
  assert.deepEqual(m.fake.lastCall("sharingPreviewUnit")?.slice(1), [GROUP, "pull", m.previewId(), "goal", "target-12cd", false]);
  assert.equal(shown.text("inspectionTitle"), "Null congruence focusing");
  shown.close();
  m.close();
});

test("a choice's comparison leads with what it decides, folding the other differences apart from what agrees", async () => {
  const fileChoice: SharingChoice = {
    choice_id: 'unit:research_file:[{"kind":"project"},"write-up/focusing.tex"]',
    kind: "update",
    unit: { family: "research_file", id: '[{"kind":"project"},"write-up/focusing.tex"]', name: "write-up/focusing.tex" },
    options: ["workspace", SIDE, "keep_both"],
    selected: SIDE,
    sources: [SIDE],
    contribution: null,
    fields: ["anchor", "object", "path"],
    related: null,
    copies: [],
  };
  let sides: unknown[] = [
    { side: "workspace", role: "Selected record", family: "node", id: "node-aa11", shape: "unit",
      content: { label: "RAYCHAUDHURI", content: "ours", dependencies: ["node-cc33"], updated_at: "2026-10-04T19:34:58Z", created_at: "2026-10-04T10:00:00Z" } },
    { side: SIDE, role: "Selected record", family: "node", id: "node-aa11", shape: "unit",
      content: { label: "RAYCHAUDHURI", content: "theirs", dependencies: ["node-ee55"], updated_at: "2026-10-04T19:34:57Z", created_at: "2026-10-04T10:00:00Z" } },
  ];
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview({ choices: [...namedPreview().choices, fileChoice] }) }),
    sharingPreviewChoice: (_origin: string, _op: string, preview_id: string) => ({ preview_id, checkpoint_id: C_COMPLETE, sides }),
  }));
  await preparePull(m);
  await m.send({ type: "inspect_choice", previewId: m.previewId(), choiceId: "unit:node:node-aa11" });
  let shown = inspector(m);
  const fields = (selector: string, attribute: string) =>
    [...shown.doc.querySelectorAll(selector)].map((node) => node.getAttribute(attribute));
  assert.deepEqual(fields("[data-differing]", "data-differing"), ["content"]);
  const undecided = shown.doc.querySelector("[data-undecided]") as HTMLDetailsElement;
  assert.equal(undecided.open, false);
  assert.equal(undecided.querySelector("summary")!.textContent, "2 other fields differ; this choice does not decide them");
  assert.deepEqual(fields("[data-undecided-field]", "data-undecided-field"), ["dependencies", "updated_at"]);
  assert.deepEqual(fields("[data-agreeing-field]", "data-agreeing-field"), ["label", "created_at"]);
  shown.close();

  // A file's choice is decided by its content: its text leads, its size and hash fold.
  const file = (side: string, data: string, object: string) => ({
    side, role: "Selected record", family: "research_file", id: fileChoice.unit.id, shape: "file",
    content: { anchor: { kind: "project" }, path: "write-up/focusing.tex", object, size: data.length, encoding: "utf-8", data },
  });
  sides = [file("workspace", "\\section{A}\nours\n", "a".repeat(64)), file(SIDE, "\\section{A}\ntheirs\n", "b".repeat(64))];
  await m.send({ type: "inspect_choice", previewId: m.previewId(), choiceId: fileChoice.choice_id });
  shown = inspector(m);
  assert.deepEqual(fields("[data-differing]", "data-differing"), ["data"]);
  assert.deepEqual(fields("[data-undecided-field]", "data-undecided-field"), ["size", "object"]);
  shown.close();
  m.close();
});

test("a retried Push names its checkpoint by the label the history lists", async () => {
  let attempts = [{ attempt_id: "push-retained", checkpoint_id: hex("9"), state: "objects_written", detail: "Folder unavailable" }];
  let rows = CHECKPOINTS;
  const m = await mount(fakeClient({
    sharingPushAttempts: () => attempts,
    sharingCheckpoints: (originId: string) => ({ origin_id: originId, checkpoints: originId === GROUP ? rows : [] }),
    confirmSharingPush: () => {
      attempts = [];
      rows = [...CHECKPOINTS, { ...CHECKPOINTS[0], checkpoint_id: hex("9"), note: { ...NO_NOTE, label: "Merged" } }];
      return PUSHED;
    },
  }));
  await m.send({ type: "retry_push", attemptId: "push-retained" });
  assert.equal(m.outcome("push"), "Pushed Merged (999999999999)");
  m.close();
});

test("each new preview opens with its summary collapsed", async () => {
  const m = await mount(fakeClient({ previewSharingPull: () => ({ ok: true, ...namedPreview() }) }));
  await preparePull(m);
  const summary = m.doc.getElementById("previewSummary") as HTMLDetailsElement;
  assert.equal(summary.open, false);
  summary.open = true;
  await m.fire("sharing_draft_changed");
  assert.equal(summary.open, true, "an update leaves it as the user set it");
  await m.send({ type: "discard_preview" });
  await preparePull(m);
  assert.equal(summary.open, false);
  m.close();
});

test("while an answer resolves, every name in a choice waits alike", async () => {
  const reply = deferred<unknown>();
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    resolveSharingPreview: () => reply.promise,
  }));
  await preparePull(m);
  const names = () => [...m.doc.querySelectorAll("#reviewTitle [data-inspect-choice], #reviewTitle [data-inspect-ref]")] as HTMLButtonElement[];
  assert.ok(names().length > 1 && names().every((node) => !node.disabled));
  const answering = m.send({ type: "answer", choiceId: "unit:node:node-aa11", answer: "workspace" });
  await new Promise((resolve) => setImmediate(resolve));
  m.sync();
  assert.ok(names().every((node) => node.disabled));
  reply.resolve({ ok: true, ...namedPreview({ preview_id: "prev-answered", answers: { "unit:node:node-aa11": "workspace" }, unresolved: [] }) });
  await answering;
  assert.ok(names().every((node) => !node.disabled));
  m.close();
});

// ---- comparisons read again keep their folds; choices that leave keep their rows ----

test("a comparison read again after an answer keeps the folds the reader opened, and is read and shown once per resolution", async () => {
  let resolved = 0;
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    resolveSharingPreview: (_o: string, _p: string, _i: string, answers: Record<string, string>) =>
      ({ ok: true, ...namedPreview({ preview_id: `prev-resolved-${++resolved}`, answers }) }),
    sharingPreviewChoice: (_o: string, _op: string, previewId: string) => ({ preview_id: previewId, sides: [
      { side: "workspace", role: "Selected record", family: "node", id: "node-aa11", shape: "unit",
        content: { label: "RAYCHAUDHURI", content: "ours", description: "d1", notes: `read from ${previewId}` } },
      { side: SIDE, role: "Selected record", family: "node", id: "node-aa11", shape: "unit",
        content: { label: "RAYCHAUDHURI", content: "theirs", description: "d2", notes: `read from ${previewId}` } },
    ] }),
  }));
  await preparePull(m);
  await m.send({ type: "inspect_choice", previewId: m.previewId(), choiceId: "unit:node:node-aa11" });
  const shown = inspector(m);
  const opening = (selector: string) => {
    const details = shown.doc.querySelector(selector) as HTMLDetailsElement;
    details.open = true;
    details.dispatchEvent(new shown.doc.defaultView!.Event("toggle"));
  };
  opening("[data-undecided]");
  opening("[data-agreeing]");
  const reads = m.fake.count("sharingPreviewChoice");
  const posts = postsOfType("inspection").length;

  await m.send({ type: "answer", choiceId: "removal:node:node-ee55", answer: "deleted" });
  await new Promise((resolve) => setImmediate(resolve));
  shown.sync();

  assert.equal(m.fake.count("sharingPreviewChoice"), reads + 1, "one read per resolution");
  assert.equal(postsOfType("inspection").length, posts + 1, "one update per resolution");
  assert.match(shown.text("inspectedContent"), /read from prev-resolved-1/);
  assert.equal((shown.doc.querySelector("[data-undecided]") as HTMLDetailsElement).open, true);
  assert.equal((shown.doc.querySelector("[data-agreeing]") as HTMLDetailsElement).open, true);
  // A new inspection opens with its folds closed.
  await m.send({ type: "inspect_choice", previewId: m.previewId(), choiceId: "unit:node:node-aa11" });
  shown.sync();
  assert.equal((shown.doc.querySelector("[data-agreeing]") as HTMLDetailsElement).open, false);
  shown.close();
  m.close();
});

test("a choice that leaves the plan above the one answered keeps its row, said no longer asked, until the preview is prepared again", async () => {
  const reply = deferred<unknown>();
  const choices = namedPreview().choices;
  const without = (id: string) => choices.filter((choice) => choice.choice_id !== id);
  let answered: unknown = null;
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    resolveSharingPreview: (_o: string, _p: string, _i: string, answers: Record<string, string>) => {
      answered = answers;
      return reply.promise;
    },
  }));
  await preparePull(m);
  const shown = () => [...m.doc.querySelectorAll("#choices > [data-choice-id]")].map((node) => node.getAttribute("data-choice-id"));
  assert.deepEqual(shown(), ["unit:node:node-aa11", "removal:node:node-ee55", "label:node:node-cc33"]);

  // Answering the last choice retires the removal above it.
  const field = (await selectReview(m, "label:node:node-cc33")).querySelector("input[data-label-answer]") as HTMLInputElement;
  field.value = "C_MINE";
  field.dispatchEvent(new m.doc.defaultView!.Event("change"));
  const answering = m.forward();
  await new Promise((resolve) => setImmediate(resolve));
  reply.resolve({ ok: true, ...namedPreview({ preview_id: "prev-answered", answers: answered as Record<string, string>, choices: without("removal:node:node-ee55") }) });
  await answering;

  assert.deepEqual(shown(), ["unit:node:node-aa11", "removal:node:node-ee55", "label:node:node-cc33"], "no choice above the answered one moved");
  const gone = m.choice("removal:node:node-ee55")!;
  assert.ok(gone.hasAttribute("data-gone"));
  assert.equal(gone.textContent!.replace(/\s+/g, " ").trim(), "OLD_CONVENTIONRemovalno longer asked");
  assert.equal(gone.querySelectorAll("input, button").length, 0, "nothing in it answers or opens");
  assert.equal((m.doc.getElementById("applyPreview") as HTMLButtonElement).disabled, true, "the open choice still waits");

  // Prepared again, the preview shows only what it offers.
  await m.send({ type: "discard_preview" });
  await preparePull(m);
  assert.equal(m.doc.querySelector("#choices [data-gone]"), null);
  m.close();
});

test("a choice that leaves the plan below the one answered is removed", async () => {
  const choices = namedPreview().choices;
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    resolveSharingPreview: (_o: string, _p: string, _i: string, answers: Record<string, string>) => ({
      ok: true,
      ...namedPreview({ preview_id: "prev-answered", answers, unresolved: [], choices: choices.filter((choice) => choice.choice_id !== "label:node:node-cc33") }),
    }),
  }));
  await preparePull(m);
  await answerKeepBoth(m);
  const shown = [...m.doc.querySelectorAll("#choices > [data-choice-id]")].map((node) => node.getAttribute("data-choice-id"));
  assert.deepEqual(shown, ["unit:node:node-aa11", "removal:node:node-ee55"]);
  m.close();
});

test("a retired comparison stays retired until it is opened again, and one read again that fails says it is the earlier preview's", async () => {
  let fail = false;
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    resolveSharingPreview: (_o: string, _p: string, _i: string, answers: Record<string, string>) =>
      ({ ok: true, ...namedPreview({ preview_id: "prev-resolved", answers }) }),
    sharingPreviewChoice: (_o: string, _op: string, previewId: string) => {
      if (fail) { throw new Error("The engine could not read the choice."); }
      return { preview_id: previewId, sides: [
        { side: "workspace", role: "Selected record", family: "node", id: "node-aa11", shape: "unit", references: [], content: { content: "ours" } },
        { side: SIDE, role: "Selected record", family: "node", id: "node-aa11", shape: "unit", references: [], content: { content: "theirs" } },
      ] };
    },
  }));
  await preparePull(m);
  await m.send({ type: "inspect_choice", previewId: m.previewId(), choiceId: "unit:node:node-aa11" });
  const shown = inspector(m);
  fail = true;
  await m.send({ type: "answer", choiceId: "removal:node:node-ee55", answer: "deleted" });
  await new Promise((resolve) => setImmediate(resolve));
  shown.sync();
  assert.match(shown.text("inspectedContent"), /^The engine could not read the choice\.Shown from the earlier preview: reading the comparison again failed\./);
  assert.match(shown.text("inspectedContent"), /ours/);

  fail = false;
  await m.send({ type: "discard_preview" });
  shown.sync();
  assert.ok(shown.doc.querySelector("[data-retired]"));
  const reads = m.fake.count("sharingPreviewChoice");
  await preparePull(m);
  shown.sync();
  assert.ok(shown.doc.querySelector("[data-retired]"), "a preview prepared again does not reopen it");
  assert.equal(m.fake.count("sharingPreviewChoice"), reads + 1, "only the inline reviewer reads the new preview");
  shown.close();
  m.close();
});

test("a workspace-only reference opens through its held preview and uses the link style", async () => {
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    sharingPreviewChoice: (_origin: string, _op: string, preview_id: string) => ({ preview_id, checkpoint_id: C_COMPLETE, sides: [
      { side: "workspace", role: "Selected record", family: "node", id: "node-aa11", shape: "unit",
        content: { label: "RAYCHAUDHURI", dependencies: ["node-mine"] },
        references: [{ field: "dependencies", family: "node", id: "node-mine", name: "MINE" }] },
      { side: SIDE, role: "Selected record", family: "node", id: "node-aa11", shape: "unit",
        content: { label: "RAYCHAUDHURI", dependencies: [] }, references: [] },
    ] }),
    sharingUnit: () => { throw new Error("The checkpoint carries no node unit 'node-mine'."); },
  }));
  await preparePull(m);
  await m.send({ type: "inspect_choice", previewId: m.previewId(), choiceId: "unit:node:node-aa11" });
  const shown = inspector(m);
  assert.match(shown.doc.querySelector("style")!.textContent!, /\.op-link-action \{/);
  (shown.doc.querySelector('[data-inspect-id="node-mine"]') as HTMLButtonElement).click();
  await shown.forward();
  assert.deepEqual(m.fake.lastCall("sharingPreviewUnit")?.slice(1), [GROUP, "pull", namedPreview().preview_id, "node", "node-mine", false]);
  assert.equal(m.fake.count("sharingUnit"), 0);
  assert.match(shown.text("inspectedContent"), /node-mine/);
  shown.close();
  m.close();
});

test("a reference in a published preview read keeps its published mode", async () => {
  const preview = namedPreview();
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...preview }),
    sharingPreviewUnit: (_origin: string, _operation: string, preview_id: string, family: string, id: string) => ({
      preview_id, checkpoint_id: C_COMPLETE, sides: [{
        side: SIDE, role: "Selected record", family, id, shape: "unit", content: { title: "Record title", target: "texkey:Sub:2025" },
        references: [{ field: "target", family: "restricted_literature_entry", id: "texkey:Sub:2025", name: "Sub:2025" }],
      }],
    }),
  }));
  await preparePull(m);
  await m.send({ type: "inspect_ref", previewId: m.previewId(), family: "change_event", id: "change-1", name: "Published change", published: true });
  const shown = inspector(m);
  assert.equal(shown.text("inspectionTitle"), "Published change");
  shown.doc.querySelector<HTMLButtonElement>('[data-inspect-id="texkey:Sub:2025"]')!.click();
  await shown.forward();
  assert.deepEqual(m.fake.lastCall("sharingPreviewUnit")?.slice(1), [
    GROUP, "pull", preview.preview_id, "restricted_literature_entry", "texkey:Sub:2025", true,
  ]);
  assert.equal(shown.text("inspectionTitle"), "Sub:2025");
  assert.equal(m.fake.count("sharingUnit"), 0);
  assert.match(shown.text("inspectedContent"), /Contents held by this preview\./);
  m.close();
});

test("a result-only preview read says the preview holds it", async () => {
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    sharingPreviewUnit: (_o: string, _op: string, preview_id: string, family: string, id: string) => ({ preview_id, checkpoint_id: C_COMPLETE, sides: [{ side: "result", role: "Selected record", family, id, references: [], shape: "file", content: { data: "copy", size: 4 } }] }),
  }));
  await preparePull(m);
  await m.send({ type: "inspect_ref", previewId: m.previewId(), family: "research_file", id: "kept" });
  const shown = inspector(m);
  assert.match(shown.text("inspectedContent"), /Contents held by this preview\./);
  m.close();
});

test("a pending preview unit read shows retirement before and after its late reply", async () => {
  let release!: (read: unknown) => void;
  let began!: () => void;
  const started = new Promise<void>(resolve => { began = resolve; });
  const reply = new Promise(resolve => { release = resolve; });
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ ok: true, ...namedPreview() }),
    sharingPreviewUnit: () => { began(); return reply; },
  }));
  try {
    await preparePull(m);
    const pending = m.send({ type: "inspect_ref", previewId: m.previewId(), family: "node", id: "node-gone" });
    await started;
    await m.send({ type: "discard_preview" });
    const shown = inspector(m);
    const retired = "This inspection belongs to a preview that is no longer shown.";
    assert.equal(shown.text("inspectedContent"), retired);
    release({ sides: [] });
    await pending;
    shown.sync();
    assert.equal(shown.text("inspectedContent"), retired);
  } finally {
    release({ sides: [] });
    m.close();
  }
});

// ---- a paper and its note under either family of their pair ----------------

const PAPER_ID = "texkey:Ada:2025";
const PAPER_NOTE = '[{"kind":"paper_dir","paper":"texkey:Ada:2025"},"read.md"]';
const OWN_PAPER_ID = "texkey:Bob:2025";

for (const family of ["literature_entry", "restricted_literature_entry"]) {
  test(`a preview contribution opens the aligned paper for ${family}`, async () => {
    const id = "arxiv:2501.00009";
    const unit = { family: "literature_entry", id, name: "Our paper" };
    const choiceId = `unit:literature_entry:${id}`;
    const base = namedPreview();
    const preview = namedPreview({ choices: [
      { ...base.choices[0], choice_id: choiceId, unit, contribution: { ...unit, family } },
    ] });
    const read = {
      preview_id: preview.preview_id, checkpoint_id: C_COMPLETE, sides: [
        { side: "workspace", role: "Selected record", family: unit.family, id, shape: "unit", content: { title: "Our paper" } },
        { side: SIDE, role: "Selected record", family, id, shape: "unit", content: { title: "Their paper" } },
      ],
    };
    const m = await mount(fakeClient({
      previewSharingPull: () => ({ ok: true, ...preview }),
      sharingPreviewChoice: () => read,
      sharingPreviewUnit: () => read,
      sharingUnit: () => { throw new Error("The checkpoint holds the paper as texkey:Sub:2025."); },
    }));
    try {
      await preparePull(m);
      m.doc.querySelector<HTMLButtonElement>(`[data-ref-family="${family}"][data-ref-id="${id}"]`)!.click();
      await m.send(m.posted.at(-1));
      const shown = inspector(m);
      assert.match(shown.text("inspectedContent"), /Their paper/);
      assert.match(shown.text("inspectedContent"), /Our paper/);
      assert.equal(m.fake.count("sharingUnit"), 0);
      if (family === "restricted_literature_entry") {
        assert.deepEqual(m.fake.lastCall("sharingPreviewUnit")?.slice(1), [GROUP, "pull", preview.preview_id, family, id, false]);
      } else {
        assert.equal(m.fake.count("sharingPreviewChoice"), 1);
      }
    } finally {
      m.close();
    }
  });
}

/** Each family's pair: a paper's two literature families, a note's two note-file families. */
const PAIRED: Record<string, string> = {
  literature_entry: "restricted_literature_entry",
  restricted_literature_entry: "literature_entry",
  research_file: "restricted_literature_file",
  restricted_literature_file: "research_file",
};

/** A client whose checkpoint holds the paper and its note as restricted and
 *  whose workspace holds them as plain, each read answering under the family
 *  that holds the unit whichever of its pair is asked, as the daemon does; the
 *  listing holds the paper, its note and a change record that refers to it. */
function pairedClient() {
  const answer = (held: Record<string, { family: string; shape: "unit" | "file"; content: unknown; references: unknown[] }>,
    family: string, id: string, refused: string) => {
    const unit = held[id];
    if (!unit || (unit.family !== family && unit.family !== PAIRED[family])) { throw new Error(refused); }
    return { family: unit.family, id, shape: unit.shape, content: unit.content, references: unit.references, database_modified: false, database_warning: null };
  };
  const checkpoint = {
    [PAPER_ID]: { family: "restricted_literature_entry", shape: "unit" as const,
      content: { title: "Focusing", notes: [{ name: "read.md" }] },
      references: [{ field: "notes[].name", family: "restricted_literature_file", id: PAPER_NOTE, name: "read.md beside Ada:2025" }] },
    [PAPER_NOTE]: { family: "restricted_literature_file", shape: "file" as const,
      content: { anchor: { kind: "paper_dir", paper: PAPER_ID }, path: "read.md", object: "a".repeat(64), size: 13, encoding: "utf-8", data: "Their notes.\n" },
      references: [] },
  };
  const workspace = {
    [PAPER_ID]: { family: "literature_entry", shape: "unit" as const,
      content: { title: "Focusing", notes: [{ name: "read.md" }, { name: "more.md" }] },
      references: [
        { field: "notes[].name", family: "research_file", id: PAPER_NOTE, name: "read.md beside Ada:2025" },
        { field: "notes[].name", family: "research_file", id: '[{"kind":"paper_dir","paper":"texkey:Ada:2025"},"more.md"]', name: "more.md beside Ada:2025" },
      ] },
    [PAPER_NOTE]: { family: "research_file", shape: "file" as const,
      content: { anchor: { kind: "paper_dir", paper: PAPER_ID }, path: "read.md", object: "b".repeat(64), size: 11, encoding: "utf-8", data: "Our notes.\n" },
      references: [] },
    // A paper of the workspace's own, which the checkpoint does not hold.
    [OWN_PAPER_ID]: { family: "literature_entry", shape: "unit" as const, content: { title: "Our own paper" }, references: [] },
  };
  return fakeClient({
    sharingUnit: (origin_id: string, checkpoint_id: string, family: string, id: string) => ({
      origin_id, checkpoint_id, ...answer(checkpoint, family, id, `The checkpoint carries no ${family} unit '${id}'.`),
    }),
    sharingWorkspaceUnit: (family: string, id: string) => answer(workspace, family, id, `The workspace has no ${family} unit '${id}'.`),
    sharingContents: (origin_id: string, checkpoint_id: string) => ({ origin_id, checkpoint_id, database_modified: false, database_warning: null, units: [
      { family: "restricted_literature_entry", id: PAPER_ID, shape: "unit", name: "Ada:2025", related: [{ family: "restricted_literature_file", id: PAPER_NOTE }] },
      { family: "restricted_literature_file", id: PAPER_NOTE, shape: "file", name: "read.md beside Ada:2025", related: [] },
      { family: "change_event", id: "chg-1", shape: "unit", name: "change to Ada:2025", related: [{ family: "restricted_literature_entry", id: PAPER_ID }] },
    ] }),
  });
}

test("a paper opened under its other literature family is shown under the family holding it, with the records that refer to it", async () => {
  const m = await mount(pairedClient());
  await m.send({ type: "inspect_unit", checkpoint: C_COMPLETE, family: "literature_entry", id: PAPER_ID, name: "Ada:2025" });
  const shown = inspector(m);
  assert.deepEqual(m.fake.lastCall("sharingUnit")?.slice(1, 5), [GROUP, C_COMPLETE, "literature_entry", PAPER_ID]);
  assert.equal(shown.text("inspectionFamily"), "restricted_literature_entry");
  assert.match(shown.text("inspectedContent"), /Related evidence and records/);
  assert.match(shown.text("inspectedContent"), /change to Ada:2025/);
  shown.close();
  m.close();
});

test("a note the workspace's column names under its other note-file family opens from the checkpoint that holds it, not as absent", async () => {
  const m = await mount(pairedClient());
  await m.send({ type: "inspect_unit", checkpoint: C_COMPLETE, family: "restricted_literature_entry", id: PAPER_ID, name: "Ada:2025" });
  const shown = inspector(m);
  const reference = [...shown.doc.querySelectorAll<HTMLButtonElement>("[data-inspect-family]")].find((node) =>
    node.dataset.inspectFamily === "research_file" && node.dataset.inspectId === PAPER_NOTE);
  assert.ok(reference, "the workspace's column names its note as a research_file");
  reference.click();
  await shown.forward();
  assert.deepEqual(m.fake.lastCall("sharingUnit")?.slice(1, 5), [GROUP, C_COMPLETE, "research_file", PAPER_NOTE]);
  assert.doesNotMatch(shown.text("inspectedContent"), /Absent from this checkpoint/);
  assert.match(shown.text("inspectedContent"), /Their notes\./);
  assert.equal(shown.text("inspectionFamily"), "restricted_literature_file");
  assert.match(shown.text("inspectedContent"), /Related evidence and records/);
  assert.ok([...shown.doc.querySelectorAll("#inspectedContent .sh-links [data-inspect-id]")].some((node) =>
    (node as HTMLElement).dataset.inspectId === PAPER_ID), "the paper, which refers to its note, is listed");
  shown.close();
  m.close();
});

test("a unit the checkpoint refuses keeps the family handed beside its title, whatever family the workspace answers under", async () => {
  const m = await mount(pairedClient());
  await m.send({ type: "inspect_unit", checkpoint: C_COMPLETE, family: "restricted_literature_entry", id: OWN_PAPER_ID, name: "Bob:2025" });
  const shown = inspector(m);
  assert.deepEqual(m.fake.lastCall("sharingWorkspaceUnit")?.slice(1, 3), ["restricted_literature_entry", OWN_PAPER_ID]);
  assert.match(shown.text("inspectedContent"), /Absent from this checkpoint\./);
  assert.match(shown.text("inspectedContent"), /Our own paper/);
  assert.equal(shown.text("inspectionFamily"), "restricted_literature_entry");
  shown.close();
  m.close();
});


test("a refusal reading a listed note through its paired family is shown", async () => {
  const fake = pairedClient();
  fake.client.sharingUnit = async () => { throw new Error("The note object is still arriving."); };
  const m = await mount(fake);
  await m.send({ type: "inspect_unit", checkpoint: C_COMPLETE, family: "research_file", id: PAPER_NOTE });
  const shown = inspector(m);
  assert.match(shown.text("inspectedContent"), /The note object is still arriving/);
  assert.doesNotMatch(shown.text("inspectedContent"), /Absent from this checkpoint/);
  shown.close();
  m.close();
});

const turn = () => new Promise<void>(resolve => setImmediate(resolve));
function inspected(): SharingInspectionView {
  const index = recorded.webviewPanelArgs.map(args => args[0]).lastIndexOf("openphysicsSharingInspection");
  recorded.webviewPanels[index]?.__receive({type: "ready"});
  return postsOfType("inspection").at(-1)!.view as SharingInspectionView;
}
function displayedHeading(shown: ReturnType<typeof inspector>) {
  return [shown.text("inspectionTitle"), shown.text("inspectionFamily"), shown.text("inspectionDetail"),
    shown.text("inspectionCheckpoint"), inspected().checkpointId];
}
const selectedId = "unit:node:node-aa11";
const removalId = "removal:node:node-ee55";
const readChoice = (m: Mounted, choiceId = selectedId, more = {}) =>
  m.send({type: "inspect_choice", previewId: m.previewId(), choiceId, ...more});
const readRef = (m: Mounted, more = {}) =>
  m.send({type: "inspect_ref", previewId: m.previewId(), family: "goal", id: "target-12cd", ...more});
const ack = (token: string) => postsOfType("inspection_action").filter(message => message.token === token).map(message => message.accepted);
const heldRow = (side: string, content: unknown, over = {}) => ({
  side, role: "Selected record", family: "node", id: "node-aa11", shape: "unit", content, references: [], ...over,
});
const comparisonRows = () => [
  heldRow("workspace", {content: "ours", label: "N", target: "g"}, {
    references: [{field: "target", family: "goal", id: "g", name: "Goal"}],
  }),
  heldRow(SIDE, {content: "theirs", label: "N", target: "g"}, {
    references: [{field: "target", family: "goal", id: "g", name: "Goal"}],
  }),
];
const heldReply = (preview_id: string, sides = comparisonRows()) => ({preview_id, checkpoint_id: C_COMPLETE, sides});
const refusal = {ok: false, errors: [{message: "Operation refused."}]};

test("the byline copies the full ID and confirms each arrival state", async () => {
  const m = await mount();
  for (const {checkpoint_id} of CHECKPOINTS) {
    await selectCheckpoint(m, checkpoint_id);
    m.doc.querySelector<HTMLButtonElement>(".sh-home-id")!.click();
    await m.forward();
    assert.equal(recorded.clipboardWrites.at(-1), checkpoint_id);
    assert.deepEqual(recorded.statusBarMessages.at(-1), ["Checkpoint ID copied.", 3000]);
  }
  await m.send({type: "copy_checkpoint_id", checkpoint: "unknown"});
  assert.equal(recorded.clipboardWrites.length, CHECKPOINTS.length);
  m.close();
});

test("Keep both withheld is a described, unavailable card after the decision group", async () => {
  const file = {...pullPreview().choices[0], unit: {family: "research_file", id: "p", name: "requirements.txt"},
    options: ["workspace", SIDE], keep_both_withheld: true};
  const offered = {...file, choice_id: "unit:research_file:q", options: [...file.options, "keep_both"]};
  const applying = deferred<unknown>();
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ok: true, ...pullPreview({choices: [file, offered], unresolved: [file.choice_id]})}),
    applySharingPull: () => applying.promise,
  }));
  await preparePull(m);
  const check = () => {
    const group = m.doc.querySelector('[role="radiogroup"]')!;
    const card = group.nextElementSibling as HTMLElement;
    assert.equal(card.id, group.getAttribute("aria-describedby"));
    assert.equal(card.getAttribute("aria-disabled"), "true");
    assert.equal(card.getAttribute("role"), "note");
    assert.equal(card.querySelector("input,button,[tabindex]"), null);
    assert.equal(card.querySelector(".sh-review-option-label")!.textContent, "Keep both");
    assert.equal(card.querySelector(".sh-review-option-hint")!.textContent,
      "Not available for this file: OpenPhysics cannot share a copy of it under another name, so only one version is kept.");
    const posts = m.posted.length;
    card.click();
    assert.equal(m.posted.length, posts);
  };
  check();
  await m.send({type: "answer", choiceId: file.choice_id, answer: "workspace"});
  check();
  const busy = m.send({type: "apply"});
  await turn(); m.sync(); check();
  applying.resolve(refusal); await busy;
  await selectReview(m, offered.choice_id);
  assert.equal(m.doc.querySelector("[data-keep-both-withheld]"), null);
  await selectReview(m, file.choice_id); check();
  m.close();
});

test("a column reference narrows held versions by side, including paired families and missing sides", async () => {
  const id = "doi:10.1/x";
  const family = "literature_entry";
  const mine = heldRow("workspace", {title: "Local paper"}, {family: "restricted_literature_entry", id});
  const theirs = heldRow(SIDE, {title: "Journal"}, {family, id});
  const third = heldRow(GROUP + ":" + C_BASE, {title: "Preprint"}, {family, id});
  let rows = [mine, theirs];
  const m = await mount(fakeClient({sharingPreviewUnit: (_o, _p, preview) => heldReply(preview, rows)}));
  await preparePull(m);
  const open = (side: string) => readRef(m, {name: "Paper", id, family, side});
  await open("workspace");
  assert.equal(inspected().checkpoint, T.reviewHeldWorkspace);
  assert.equal(inspected().family, mine.family);
  assert.equal(inspected().browseAvailable, false);
  assert.equal(inspected().columns.length, 1);
  assert.deepEqual(m.fake.lastCall("sharingPreviewUnit")?.slice(1), [GROUP, "pull", m.previewId(), family, id, false]);
  for (const absent of [[], [{...mine, content: null}]]) {
    rows = [...absent, theirs]; await open("workspace");
    assert.equal(inspected().name, "Paper");
    assert.equal(inspected().checkpointId, C_COMPLETE);
    assert.equal(inspected().browseAvailable, true);
    rows = [...absent, theirs, third]; await open("workspace");
    assert.equal(inspected().name, "Paper");
    assert.equal(inspected().checkpoint, "");
    assert.equal(inspected().columns.length, 2);
    assert.equal(inspected().browseAvailable, false);
  }
  rows = [mine, theirs]; await open("absent");
  assert.deepEqual(inspected().columns.map(c => c.content), [mine.content, theirs.content]);
  rows = rows.map(row => ({...row, content: null})); await open("workspace");
  assert.deepEqual(inspected().columns.map(c => c.absent), [T.absentSide, T.absentSide]);
  assert.equal(m.fake.count("sharingWorkspaceUnit"), 0);
  assert.equal(m.fake.count("sharingUnit"), 0);
  rows = [third]; await open(third.side);
  const shown = inspector(m);
  const browse = shown.doc.querySelector<HTMLButtonElement>("[data-browse-checkpoint]")!;
  browse.click();
  await shown.view.__receive({...shown.posted.at(-1), checkpoint: C_COMPLETE});
  assert.deepEqual(m.fake.lastCall("sharingContents"), ["sharingContents", GROUP, C_BASE]);
  m.close(); shown.close();
});

test("whole overlaps pair the papers while a focused reference keeps the selected record's identity", async () => {
  const doi = "doi:10.1/x", arxiv = "arxiv:2501.00001";
  const choice = {...pullPreview().choices[0], kind: "overlap", unit: {family: "literature_entry", id: doi, name: "Ada:2025"},
    related: {family: "literature_entry", id: arxiv, name: "Bob:2024"}};
  const paper = (who: string, role: string, id: string, title?: string) =>
    heldRow(who, title ? {title} : null, {role, id, family: "literature_entry"});
  let rows = [paper("workspace", "Selected record", doi), paper(SIDE, "Selected record", doi, "Journal"),
    paper("workspace", "Related record", arxiv, "Ours"), paper(SIDE, "Related record", arxiv, "Preprint")];
  let refuseRead = false;
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ok: true, ...pullPreview({choices: [choice]})}),
    sharingPreviewChoice: (_o, _p, preview) => {
      if (refuseRead) throw new Error("Read failed");
      return heldReply(preview, rows);
    },
  }));
  await preparePull(m); await readChoice(m);
  assert.equal(inspected().name, "Ada:2025");
  assert.deepEqual(inspected().columns.map(c => c.content), [rows[2].content, rows[1].content]);
  assert.deepEqual(inspected().others?.map(c => c.content), [rows[3].content]);
  await readRef(m, {...choice.unit, name: "Ada:2025a", side: "workspace"});
  assert.equal(inspected().name, "Ada:2025a");
  assert.deepEqual(inspected().others?.map(c => c.content), [rows[2].content, rows[3].content]);
  refuseRead = true;
  await m.send({type: "answer", choiceId: selectedId, answer: "workspace"});
  assert.equal(inspected().note, T.earlierComparison);
  assert.equal(inspected().name, "Ada:2025a");
  refuseRead = false;
  rows = [paper(`${GROUP}:${C_BASE}`, "Selected record", arxiv, "Source identity")];
  await m.send({type: "answer", choiceId: selectedId, answer: SIDE});
  const shown = inspector(m);
  const heading = [choice.unit.name, choice.unit.family, arxiv, C_BASE.slice(0, 12), C_BASE];
  assert.deepEqual(displayedHeading(shown), heading);
  assert.equal(inspected().browseAvailable, true);
  await m.send({type: "discard_preview"});
  shown.sync();
  assert.equal(inspected().retired, "choice");
  assert.deepEqual(displayedHeading(shown), heading);
  assert.equal(inspected().browseAvailable, false);
  assert.equal(m.fake.count("sharingPreviewUnit"), 0);
  shown.close();
  m.close();
});

test("a successful resolve retires a paper reference under its displayed workspace family and heading", async () => {
  const paper = {family: "literature_entry", id: PAPER_ID, name: "Ada:2025"};
  const rows = [
    heldRow("workspace", {title: "Local paper"}, {family: "restricted_literature_entry", id: paper.id}),
    heldRow(SIDE, {title: "Incoming paper"}, {family: paper.family, id: paper.id}),
  ];
  const m = await mount(fakeClient({sharingPreviewUnit: (_o, _p, id) => heldReply(id, rows)}));
  await preparePull(m);
  const previewId = m.previewId();
  await readRef(m, {...paper, side: "workspace"});
  const shown = inspector(m);
  const heading = [paper.name, "restricted_literature_entry", paper.id, T.reviewHeldWorkspace, C_COMPLETE];
  assert.deepEqual(displayedHeading(shown), heading);
  assert.deepEqual(inspected().columns.map(column => column.content), [rows[0].content]);
  await answerKeepBoth(m);
  shown.sync();
  assert.ok(m.previewId() && m.previewId() !== previewId);
  assert.equal(shown.text("inspectedContent"), T.retiredPreviewInspection);
  assert.deepEqual(displayedHeading(shown), heading);
  assert.equal(inspected().browseAvailable, false);
  shown.close(); m.close();
});

test("Discard keeps the workspace heading of a held Goal present only on that side", async () => {
  const goal = {family: "goal", id: "target-12cd"};
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ok: true, ...namedPreview()}),
    sharingPreviewUnit: (_o, _p, id) => heldReply(id, [
      heldRow("workspace", {label: "Null congruence focusing"}, goal), heldRow(SIDE, null, goal),
    ]),
  }));
  await preparePull(m);
  m.doc.querySelector<HTMLButtonElement>(`#reviewTitle [data-ref-id="${goal.id}"]`)!.click();
  await m.forward();
  const shown = inspector(m);
  const heading = ["Null congruence focusing", goal.family, goal.id, T.reviewHeldWorkspace, C_COMPLETE];
  assert.deepEqual(displayedHeading(shown), heading);
  m.doc.getElementById("discardPreview")!.click();
  await m.forward(); shown.sync();
  assert.equal(shown.text("inspectedContent"), T.retiredPreviewInspection);
  assert.deepEqual(displayedHeading(shown), heading);
  assert.equal(inspected().browseAvailable, false);
  shown.close(); m.close();
});

for (const kind of ["overlap", "support"] as const) {
  test(`an exact ${kind} version opened from review keeps its full heading after Discard`, async () => {
    const overlap = kind === "overlap";
    const unit = overlap ? {family: "literature_entry", id: "doi:10.1/x", name: "Ada:2025"}
      : {family: "node", id: "node-aa11", name: "RAYCHAUDHURI"};
    const related = overlap ? {family: "restricted_literature_entry", id: "arxiv:2501.00001", name: "Bob:2024"}
      : {family: "goal", id: "target-12cd", name: "Null congruence focusing"};
    const role = overlap ? "Related record" : "Required support";
    const side = overlap ? "workspace" : SIDE;
    const choiceId = `${kind}:${unit.family}:${unit.id}:${overlap ? "literature_entry" : related.family}:${related.id}`;
    const choice = {...namedPreview().choices[0], choice_id: choiceId, kind, unit, related,
      options: overlap ? ["workspace", SIDE] : ["include", "exclude"], fields: [overlap ? "title" : "target"]};
    const selectedRow = {family: unit.family, id: unit.id};
    const relatedRow = {family: related.family, id: related.id, role};
    const rows = [
      heldRow("workspace", overlap ? {title: "Local record"} : {target: null}, selectedRow),
      heldRow(SIDE, overlap ? {title: "Incoming record"} : {target: related.id}, selectedRow),
      heldRow("workspace", overlap ? {title: "Previous edition"} : null, relatedRow),
      heldRow(SIDE, overlap ? {title: "Preprint"} : {label: "Incoming Goal label"}, relatedRow),
    ];
    const m = await mount(fakeClient({
      previewSharingPull: () => ({ok: true, ...namedPreview({choices: [choice], unresolved: [choiceId]})}),
      sharingPreviewChoice: (_o, _p, id) => heldReply(id, rows),
    }));
    await preparePull(m);
    const link = (side: string, role: string) => m.doc.querySelector<HTMLButtonElement>(
      `#reviewEvidence [data-inspect-side="${side}"][data-inspect-role="${role}"]`)!;
    const relatedLink = link(SIDE, role);
    (relatedLink.closest("details") as HTMLDetailsElement).open = true;
    assert.equal(relatedLink.textContent, related.name);
    if (overlap) assert.equal(link("workspace", "Selected record").textContent, unit.name);
    link(side, role).click();
    await m.forward();
    const shown = inspector(m);
    const heading = () => ["inspectionTitle", "inspectionFamily", "inspectionDetail", "inspectionCheckpoint"].map(shown.text);
    const expected = [related.name, related.family, related.id, overlap ? T.reviewHeldWorkspace : "Ada · Two-loop check (222222222222)"];
    assert.deepEqual(heading(), expected);
    assert.deepEqual(inspected().columns.map(column => column.content), [rows.find(row => row.side === side && row.role === role)!.content]);
    m.doc.getElementById("discardPreview")!.click();
    await m.forward(); shown.sync();
    assert.ok(shown.doc.querySelector("[data-retired]"));
    assert.deepEqual(heading(), expected);
    shown.close(); m.close();
  });
}

test("held directory metadata is listed once per side across comparison, version, reference and kept copy", async () => {
  const dir = {family: "record_directory", id: "dir", name: "Records"};
  const copy = {...dir, id: "copy", name: "Records copy"};
  const choice = {...pullPreview().choices[0], unit: dir, copies: [copy], selected: "keep_both"};
  const content = {path: "records", fields: {}, members: [{path: "notes.txt", size: 12, object: "a1b2c3"}]};
  const rows = ["workspace", SIDE].map(side => heldRow(side, content, {...dir, shape: "directory"}));
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ok: true, ...pullPreview({choices: [choice], unresolved: []})}),
    sharingPreviewChoice: (_o, _p, preview) => heldReply(preview, rows),
    sharingPreviewUnit: (_o, _p, preview) => heldReply(preview, [heldRow("result", content, {...copy, shape: "directory"})]),
  }));
  await preparePull(m);
  await readChoice(m);
  const shown = inspector(m);
  const check = (count: number) => {
    shown.sync();
    assert.equal(shown.text("inspectedContent").split("a1b2c3").length - 1, count);
    assert.match(shown.text("inspectedContent"), /notes\.txt/);
    assert.match(shown.text("inspectedContent"), /12/);
    assert.equal(shown.doc.querySelector("[data-inspect-member]"), null);
  };
  check(2);
  await readChoice(m, selectedId, {side: SIDE, role: "Selected record"}); check(1);
  await readRef(m, {...dir, side: "workspace"}); check(1);
  const generation = inspected().generation, previewId = m.previewId();
  await shown.view.__receive({type: "inspect_unit", generation, previewId, ...dir});
  await shown.view.__receive({type: "inspect_member", generation, previewId, member: "notes.txt"});
  await shown.view.__receive({type: "browse", generation, previewId, checkpoint: C_COMPLETE});
  assert.equal(inspected().generation, generation);
  m.doc.querySelector<HTMLButtonElement>('[data-kept-both] [data-ref-id="copy"]')!.click();
  await m.forward(); check(1);
  assert.equal(inspected().checkpoint, T.previewResult);
  assert.equal(m.fake.count("sharingWorkspaceUnit") + m.fake.count("sharingUnit"), 0);
  m.close(); shown.close();
});

for (const family of ["research_file", "node"]) {
  test(`a kept ${family} copy with no label choice reads its own result`, async () => {
    const copy = {family, id: "copy", name: "Kept"};
    const choice = {...pullPreview().choices[0], unit: {family, id: "initial"}, copies: [copy], selected: "keep_both"};
    const content = family === "research_file" ? {path: "held-copy.tex", data: "incoming bytes", encoding: "utf-8", size: 14} : {label: "Kept"};
    const m = await mount(fakeClient({
      previewSharingPull: () => ({ok: true, ...pullPreview({revisit: family === "node", choices: [choice], unresolved: []})}),
      sharingPreviewUnit: (_o, _p, preview) => heldReply(preview, [heldRow("result", content, {...copy, shape: family === "node" ? "unit" : "file"})]),
    }));
    await preparePull(m);
    m.doc.querySelector<HTMLButtonElement>('[data-kept-both] [data-inspect-ref]')!.click();
    await m.forward();
    assert.deepEqual(m.fake.lastCall("sharingPreviewUnit")?.slice(-3), [family, "copy", false]);
    assert.deepEqual(inspected().columns[0].content, content);
    m.close();
  });
}

for (const route of ["unit", "choice"]) {
  for (const failure of ["unavailable", "reject"]) {
    test(`deferred ${route} acquisition (${failure}) keeps the previous subject and reports in the review`, async () => {
      const m = await mountWithClientGate();
      await preparePull(m);
      await m.send({type: "inspect_unit", checkpoint: C_COMPLETE, family: "node", id: "prior"});
      const generation = inspected().generation;
      const gate = m.pauseClient();
      if (route === "choice") await m.send({type: "select_review_choice", choiceId: removalId, previewId: m.previewId()});
      const open = route === "choice" ? readChoice(m, removalId, {actionToken: "attempt"}) : readRef(m, {actionToken: "attempt"});
      if (failure === "reject") gate.reject(new Error("provider refused")); else gate.resolve(undefined);
      await open;
      assert.deepEqual(ack("attempt"), [false]);
      assert.equal(inspected().generation, generation);
      assert.equal(m.outcome("preview"), T.engineDown);
      assert.doesNotMatch(m.outcome("top"), /not connected/);
      m.close();
    });
  }
}

for (const subject of ["browse", "inspect_side", "inspect_unit"]) {
  test(`a failed native acquisition for ${subject} is shown in its inspector`, async () => {
    const m = await mountWithClientGate();
    const gate = m.pauseClient();
    const open = m.send({type: subject, checkpoint: C_COMPLETE, side: SIDE, family: "node", id: "native", actionToken: "native"});
    assert.deepEqual(ack("native"), [true]);
    gate.reject(new Error("client acquisition failed"));
    await open;
    const shown = inspector(m);
    assert.match(shown.text("inspectedContent"), /client acquisition failed/);
    if (subject === "browse") {
      shown.doc.querySelector<HTMLButtonElement>("[data-browse-checkpoint]")!.click();
      await shown.forward();
      assert.deepEqual(m.fake.lastCall("sharingContents"), ["sharingContents", GROUP, C_COMPLETE]);
    }
    m.close(); shown.close();
  });
}

test("a newer native inspection owns its result across deferred and rejected opens", async () => {
  const m = await mountWithClientGate();
  await preparePull(m);
  const gate = m.pauseClient();
  const first = readRef(m, {actionToken: "slow"});
  await m.send({type: "inspect_side", side: SIDE, family: "node", id: "next", actionToken: "next"});
  await readChoice(m, selectedId, {previewId: "stale", actionToken: "stale"});
  gate.resolve(m.fake.client); await first;
  assert.equal(inspected().detail, "next");
  assert.deepEqual([ack("slow"), ack("next"), ack("stale")], [[false], [true], [false]]);
  assert.equal(m.fake.count("sharingPreviewUnit"), 0);
  m.close();
});

for (const fails of [false, true]) {
  test(`closing during held acquisition rejects the click without publishing an outcome (failure: ${fails})`, async () => {
    const m = await mountWithClientGate();
    await preparePull(m); await readChoice(m);
    const shown = inspector(m);
    const gate = m.pauseClient(), pending = readRef(m, {actionToken: "closing"});
    shown.view.dispose();
    if (fails) gate.reject(new Error("offline")); else gate.resolve(m.fake.client);
    await pending;
    assert.deepEqual(ack("closing"), [false]);
    assert.equal(m.outcome("preview"), "");
    assert.equal(m.panel.inspectionPanel.isOpen, false);
    m.close(); shown.close();
  });
}

test("only the sending webview's lifetime controls its held open and ready handshake", async () => {
  const m = await mountWithClientGate(fakeClient({sharingPreviewChoice: (_o, _p, id) => heldReply(id)}));
  await preparePull(m); await readChoice(m);
  const shown = inspector(m);
  const gate = m.pauseClient(), pending = readRef(m, {actionToken: "old"});
  m.view.dispose();
  const generation = inspected().generation;
  gate.resolve(m.fake.client); await pending;
  assert.equal(m.fake.count("sharingPreviewUnit"), 0);
  assert.equal(inspected().generation, generation);
  const link = shown.doc.querySelector<HTMLButtonElement>("[data-preview-id][data-inspect-family]")!;
  link.click(); await shown.forward();
  assert.equal(inspected().detail, "g");
  await m.panel.open();
  const fresh = recorded.webviewPanels.at(-1)!;
  await m.view.__receive({type: "ready"});
  await m.view.__receive({type: "inspect_side", side: SIDE, family: "node", id: "obsolete"});
  assert.equal(fresh.__posts.length, 0);
  assert.equal(m.fake.count("sharingPreviewUnit"), 1);
  assert.equal(inspected().detail, "g");
  await fresh.__receive({type: "ready"});
  assert.ok(fresh.__posts.length);
  m.close(); shown.close();
});

test("obsolete Browse acquisition and result never repost their subjects", async () => {
  const result = deferred<unknown>();
  const m = await mountWithClientGate(fakeClient({sharingContents: () => result.promise}));
  const gate = m.pauseClient();
  const older = m.send({type: "browse", checkpoint: C_COMPLETE});
  const next = m.send({type: "browse", checkpoint: C_BASE});
  await turn();
  await m.send({type: "inspect_side", side: "workspace", family: "node", id: "current"});
  const count = postsOfType("inspection").length;
  gate.resolve(m.fake.client); result.resolve({checkpoint_id: C_BASE, origin_id: GROUP, units: []});
  await Promise.all([older, next]);
  assert.equal(m.fake.count("sharingContents"), 1);
  assert.equal(postsOfType("inspection").length, count);
  m.close();
});

test("a new proposal retires an inspection even with the same choice ID and a failed preparation preserves it", async () => {
  let fail = false;
  const m = await mount(fakeClient({previewSharingPull: () => fail ? refusal : {ok: true, ...pullPreview()}}));
  await preparePull(m); await readChoice(m);
  const view = inspected();
  fail = true; await m.send({type: "prepare_policy", policy: "lower"});
  assert.equal(inspected(), view);
  fail = false; await m.send({type: "prepare_policy", policy: "lower"});
  assert.equal(inspected().retired, "choice");
  m.close();
});

for (const busy of [false, true]) {
  test(`an inspector joining a deferred inline read takes ownership only after dispatch (busy: ${busy})`, async () => {
    const applying = deferred<unknown>();
    const m = await mountWithClientGate(fakeClient({applySharingPull: () => applying.promise}));
    await preparePull(m); await readChoice(m);
    const previous = inspected();
    const gate = m.pauseClient();
    await m.send({type: "select_review_choice", choiceId: removalId, previewId: m.previewId()});
    const opening = readChoice(m, removalId, {actionToken: "joined"});
    const operation = busy ? m.send({type: "apply"}) : undefined;
    gate.resolve(m.fake.client); await opening;
    assert.deepEqual(ack("joined"), [!busy]);
    if (busy) {
      assert.equal(inspected().generation, previous.generation);
      assert.equal(m.fake.count("sharingPreviewChoice"), 1);
      applying.resolve(refusal); await operation;
      await turn(); m.sync();
    }
    assert.equal(m.fake.count("sharingPreviewChoice"), 2);
    assert.equal(m.doc.querySelector("[data-retry-review]"), null);
    if (!busy) assert.equal(inspected().detail, "node-ee55");
    m.close();
  });
}

test("a failed inline read stays cached until Retry or a new inspection", async () => {
  let failed = true, attempts = 0;
  const m = await mount(fakeClient({sharingPreviewChoice: (_o, _p, id) => {
    attempts++;
    if (failed) throw new Error("Read failed");
    return heldReply(id);
  }}));
  await preparePull(m);
  await m.fire("sharing_draft_changed");
  await m.fire("sharing_draft_changed");
  assert.equal(attempts, 1);
  m.doc.querySelector<HTMLButtonElement>("[data-retry-review]")!.click(); await m.forward();
  assert.equal(attempts, 2);
  failed = false; await readChoice(m);
  assert.equal(attempts, 3);
  assert.equal(inspected().error, undefined);
  assert.equal(m.doc.querySelector("[data-retry-review]"), null);
  m.close();
});

for (const action of ["answer", "Apply in flight", "Apply refused"]) {
  test(`a late acquisition failure cannot replace the outcome of ${action}`, async () => {
    const operation = deferred<unknown>();
    const m = await mountWithClientGate(fakeClient({
      resolveSharingPreview: () => operation.promise,
      applySharingPull: () => operation.promise,
    }));
    await preparePull(m); await readChoice(m);
    const gate = m.pauseClient(), pending = readRef(m, {actionToken: "deferred"});
    let running;
    if (action.startsWith("Apply")) {
      running = m.send({type: "apply"});
      if (action === "Apply refused") { operation.resolve(refusal); await running; }
    } else {
      running = m.send({type: "answer", choiceId: removalId, answer: "deleted"});
    }
    await turn();
    gate.reject(new Error("offline")); await pending;
    assert.deepEqual(ack("deferred"), [false]);
    assert.doesNotMatch(m.outcome("preview"), /not connected/);
    operation.resolve(action.startsWith("Apply") ? refusal : {ok: true, ...pullPreview({preview_id: "settled"})});
    await running;
    assert.doesNotMatch(m.outcome("preview"), /not connected/);
    if (action.startsWith("Apply")) assert.match(m.outcome("preview"), /Operation refused/);
    m.close();
  });
}

for (const fails of [false, true]) {
  test(`an accepted refresh completes while Apply runs (read failure: ${fails})`, async () => {
    const refreshed = deferred<unknown>(), applying = deferred<unknown>();
    const m = await mount(fakeClient({
      sharingPreviewChoice: (_o, _p, id) => id === pullPreview().preview_id ? heldReply(id) : refreshed.promise,
      applySharingPull: () => applying.promise,
    }));
    await preparePull(m); await readChoice(m);
    const shown = inspector(m);
    await m.send({type: "answer", choiceId: selectedId, answer: "workspace"});
    const running = m.send({type: "apply"});
    if (fails) refreshed.reject(new Error("choice read failed")); else refreshed.resolve(heldReply(m.previewId()!));
    await turn(); shown.sync();
    assert.equal(inspected().loading, false);
    assert.equal(inspected().interactive, false);
    if (fails) assert.match(shown.text("inspectedContent"), /choice read failed.*earlier preview/);
    const controls = [...shown.doc.querySelectorAll<HTMLButtonElement>("[data-preview-id]")];
    assert.ok(controls.some(button => button.hasAttribute("data-browse-checkpoint")));
    assert.ok(controls.every(button => button.getAttribute("aria-disabled") === "true"));
    const posts = postsOfType("inspection").length;
    applying.resolve(refusal); await running; shown.sync();
    assert.equal(postsOfType("inspection").length, posts);
    assert.ok(controls.every(button => (button.getAttribute("aria-disabled") === "true") === fails));
    m.close(); shown.close();
  });
}

for (const offered of [true, false]) {
  for (const prior of ["pending", "refresh pending", "unit pending", "unit displayed"]) {
    test(`queued resolution leaves ${prior} in its correct state before Retry (choice offered: ${offered})`, async () => {
      const first = deferred<unknown>(), read = deferred<unknown>();
      const unit = prior.startsWith("unit");
      let resolves = 0, pendingRead = prior !== "refresh pending";
      const next = (id: string) => ({ok: true, ...pullPreview({preview_id: id,
        choices: pullPreview().choices.filter(row => offered || row.choice_id !== selectedId)})});
      const m = await mount(fakeClient({
        sharingPreviewChoice: (_o, _op, id, key) => !unit && pendingRead && key === selectedId ? read.promise : heldReply(id),
        sharingPreviewUnit: (_o, _op, id) => prior === "unit displayed" ? heldReply(id) : read.promise,
        resolveSharingPreview: () => {
          resolves++;
          if (prior === "refresh pending" && resolves === 1) return {ok: true, ...pullPreview({preview_id: "refresh"})};
          const round = resolves - Number(prior === "refresh pending");
          return round === 1 ? first.promise : round === 2 ? refusal : next("retried");
        },
      }));
      await preparePull(m);
      const opening = unit ? readRef(m) : readChoice(m);
      await turn();
      const shown = inspector(m);
      if (prior === "refresh pending") {
        await opening; pendingRead = true;
        await m.send({type: "answer", choiceId: removalId, answer: "kept_flagged"});
      }
      const answering = m.send({type: "answer", choiceId: removalId, answer: "deleted"});
      await turn();
      await m.send({type: "select_review_choice", previewId: m.previewId(), choiceId: removalId});
      await m.send({type: "answer", choiceId: removalId, answer: "kept_flagged"});
      first.resolve(next("intermediate"));
      await answering; shown.sync();
      if (unit) assert.equal(inspected().retired, "unit");
      else {
        assert.match(shown.text("inspectedContent"), /Refreshing the held comparison/);
        if (prior === "pending") assert.equal(shown.text("inspectedContent"), T.reviewEvidenceWaiting);
        else assert.match(shown.text("inspectedContent"), /ours/);
        assert.equal(shown.doc.querySelector("[data-browse-checkpoint]:not([aria-disabled='true'])"), null);
      }
      pendingRead = false;
      read.resolve(heldReply("obsolete")); await opening; await turn();
      await m.send({type: "resolve_answers"}); shown.sync();
      assert.equal(inspected().loading, false);
      if (unit || !offered) assert.equal(inspected().retired, unit ? "unit" : "choice");
      else assert.equal(inspected().preview?.id, "retried");
      m.close(); shown.close();
    });
  }
}

for (const fate of ["sent", "failed", "closed", "superseded", "cancelled"]) {
  test(`a deferred refresh has one owner and one dispatch when ${fate}`, async () => {
    const applying = deferred<unknown>();
    let pauseRefresh = () => {};
    const m = await mountWithClientGate(fakeClient({
      resolveSharingPreview: () => {
        pauseRefresh();
        return {ok: true, ...pullPreview({preview_id: "renewed"})};
      },
      sharingPreviewChoice: (_o, _p, id) => heldReply(id),
      applySharingPull: () => applying.promise,
    }));
    await preparePull(m); await readChoice(m);
    const shown = inspector(m);
    await selectReview(m, removalId);
    let acquisition!: ReturnType<typeof m.pauseClient>;
    pauseRefresh = () => { acquisition = m.pauseClient(); };
    await m.send({type: "answer", choiceId: removalId, answer: "deleted"});
    const calls = m.fake.count("sharingPreviewChoice");
    await m.fire("sharing_draft_changed"); await m.fire("sharing_draft_changed");
    assert.equal(m.fake.count("sharingPreviewChoice"), calls);
    const generation = inspected().generation;
    if (fate === "closed") shown.view.dispose();
    if (fate === "superseded") await readRef(m);
    const running = fate === "cancelled" ? m.send({type: "apply"}) : undefined;
    if (fate === "failed" || fate === "superseded") acquisition.reject(new Error("offline"));
    else acquisition.resolve(m.fake.client);
    await turn(); shown.sync();
    if (fate === "failed") {
      assert.equal(inspected().generation, generation);
      assert.match(shown.text("inspectedContent"), /offline.*earlier preview/);
      await m.fire("sharing_draft_changed");
      assert.equal(m.fake.count("sharingPreviewChoice"), calls);
    } else if (fate === "closed") {
      assert.equal(m.panel.inspectionPanel.isOpen, false);
    } else if (fate === "superseded") {
      assert.equal(inspected().detail, "target-12cd");
      assert.equal(inspected().error, undefined);
    } else {
      if (running) {
        assert.equal(m.fake.count("sharingPreviewChoice"), calls);
        applying.resolve(refusal); await running; await turn();
      }
      assert.equal(inspected().preview?.id, "renewed");
      assert.equal(m.fake.count("sharingPreviewChoice"), calls + 1);
    }
    m.close(); shown.close();
  });
}

test("a late cancellation cannot evict the successor read for the same choice", async () => {
  const m = await mountWithClientGate();
  await preparePull(m);
  const old = m.pauseClient();
  await m.send({type: "select_review_choice", choiceId: removalId, previewId: m.previewId()});
  await m.send({type: "answer", choiceId: removalId, answer: "deleted"});
  const calls = m.fake.count("sharingPreviewChoice");
  old.resolve(m.fake.client); await turn(); await m.fire("sharing_draft_changed");
  assert.equal(m.fake.count("sharingPreviewChoice"), calls);
  m.close();
});

for (const change of ["discard", "busy"]) {
  test(`a ${change} at shared call dispatch prevents a joining open from taking ownership`, async () => {
    let dispatch = () => {};
    const m = await mountWithClientGate(fakeClient({
      sharingPreviewChoice: (_o, _p, id) => { dispatch(); return heldReply(id); },
      applySharingPull: () => refusal,
    }));
    await preparePull(m); await readChoice(m);
    const previous = inspected(), gate = m.pauseClient();
    await m.send({type: "select_review_choice", choiceId: removalId, previewId: m.previewId()});
    const open = readChoice(m, removalId, {actionToken: "gap"});
    let running: Promise<void> | undefined;
    dispatch = () => { running = m.send({type: change === "discard" ? "discard_preview" : "apply"}); };
    gate.resolve(m.fake.client); await open; await running;
    assert.deepEqual(ack("gap"), [false]);
    assert.equal(inspected().opened, previous.opened);
    m.close();
  });
}

for (const mode of ["displayed", "earlier", "error", "loading"]) {
  test(`a replacement signals waiting before the daemon identity read settles: ${mode}`, async () => {
    let fail = mode === "error";
    let blockHealth = false;
    const health = deferred<unknown>(), loading = deferred<unknown>();
    const m = await mount(fakeClient({
      health: () => blockHealth ? health.promise : DAEMON,
      sharingPreviewChoice: (_o, _p, id) => {
        if (fail) throw new Error("read error");
        if (mode === "loading" && id === pullPreview().preview_id) return loading.promise;
        return heldReply(id);
      },
      applySharingPull: () => ({...refusal, preview: pullPreview({preview_id: "refreshed"})}),
    }));
    await preparePull(m);
    const opening = readChoice(m); await turn();
    const shown = inspector(m);
    if (mode !== "loading") await opening;
    if (mode === "earlier") {
      fail = true;
      await m.send({type: "answer", choiceId: removalId, answer: "deleted"});
      shown.sync();
      assert.match(shown.text("inspectedContent"), /earlier preview/);
    }
    const before = postsOfType("inspection").length;
    const fold = shown.doc.querySelector("details[data-fold] summary") as HTMLElement | null;
    fold?.focus(); shown.doc.documentElement.scrollTop = 67;
    blockHealth = true; fail = false;
    const applying = m.send({type: "apply"}); await turn(); shown.sync();
    assert.match(shown.text("inspectedContent"), /Refreshing the held comparison/);
    if (mode === "error" || mode === "loading") {
      assert.equal(shown.text("inspectedContent"), T.reviewEvidenceWaiting);
      assert.equal(shown.doc.querySelector("[data-browse-checkpoint]"), null);
    } else {
      assert.equal(postsOfType("inspection").length, before);
      assert.equal(shown.doc.activeElement, fold);
      assert.equal(shown.doc.documentElement.scrollTop, 67);
      assert.equal(shown.doc.querySelector("[data-read-error]"), null);
      assert.equal(shown.doc.querySelector("[data-preview-id]:not([aria-disabled='true'])"), null);
    }
    health.resolve(DAEMON); loading.resolve(heldReply(pullPreview().preview_id));
    await applying; await opening; await turn();
    assert.equal(inspected().preview?.id, "refreshed");
    m.close(); shown.close();
  });
}

for (const missing of ["null", "omitted"]) {
  test(`stale main and inspector messages cannot replace an exact version that went absent: ${missing}`, async () => {
    const version = heldRow(SIDE, {title: "Paper title"}, {family: "restricted_literature_entry", id: "texkey:Ada:2025", role: "Related record"});
    const preview = namedPreview();
    const related = {family: version.family, id: version.id, name: "Ada:2025"};
    const unit = {family: "literature_entry", id: "doi:10.1/x", name: "Other paper"};
    const choiceId = `overlap:literature_entry:${unit.id}:literature_entry:${related.id}`;
    const overlap = {...preview.choices[0], choice_id: choiceId, kind: "overlap", unit, related, options: ["workspace", SIDE], fields: ["title"]};
    const choices = [overlap, ...preview.choices.slice(1)];
    const absent = {...version, family: "literature_entry", id: "texkey:Other", content: null};
    const selected = heldRow(SIDE, {title: "Incoming record"}, {family: unit.family, id: unit.id});
    const m = await mount(fakeClient({
      previewSharingPull: () => ({ok: true, ...preview, choices, unresolved: [choiceId]}),
      resolveSharingPreview: (_o, _p, _id, answers) => ({ok: true, ...preview, answers, unresolved: [choiceId],
        sides: preview.sides!.map(side => ({...side, collaborator_name: "Bob"})),
        choices: [{...overlap, related: {...related, name: "Other"}}, ...choices.slice(1)]}),
      sharingPreviewChoice: (_o, _p, id) => heldReply(id, [selected, ...(id === preview.preview_id ? [version] : missing === "null" ? [absent] : [])]),
    }));
    await preparePull(m);
    const old = m.previewId(); await readChoice(m, choiceId, {side: SIDE, role: version.role});
    const shown = inspector(m), generation = inspected().generation;
    const heading = inspected().checkpoint, columnHeading = inspected().columns[0].title;
    assert.match(heading, /Ada/);
    await m.send({type: "answer", choiceId: removalId, answer: "deleted"});
    assert.equal(inspected().columns[0].absent, T.absentSide);
    assert.equal(inspected().browseAvailable, false);
    assert.equal(inspected().detail, version.id);
    assert.equal(inspected().family, version.family);
    assert.equal(inspected().name, related.name);
    assert.equal(inspected().checkpoint, heading);
    assert.equal(inspected().columns[0].title, columnHeading);
    await readRef(m, {previewId: old, actionToken: "obsolete"});
    await m.send({type: "select_review_choice", choiceId: removalId, previewId: old});
    assert.equal((postsOfType("state").at(-1)!.reviewChoice as {id: string}).id, choiceId);
    await readRef(m);
    await shown.view.__receive({type: "inspect_preview_ref", generation, previewId: m.previewId(), published: false, family: "node", id: "ignored"});
    assert.deepEqual(ack("obsolete"), [false]);
    assert.equal(m.fake.count("sharingPreviewUnit"), 1);
    m.close(); shown.close();
  });
}

function clickOpener(m: Mounted, selector: string) {
  const button = m.doc.querySelector<HTMLButtonElement>(selector)!;
  button.click();
  const message = m.posted.at(-1)!;
  assert.equal(typeof message.actionToken, "string");
  return message;
}

const choiceOpener = "#reviewTitle [data-inspect-choice]";
const versionOpener = "#reviewEvidence [data-inspect-choice][data-inspect-side]";

for (const refused of [0, 1, 18]) {
  test(`focus follows the accepted opener across ${refused} refusals with its acknowledgement in transit`, async () => {
    const m = await mount(fakeClient({sharingPreviewChoice: (_o, _p, id) => heldReply(id)}));
    await preparePull(m);
    m.holdPosts(true);
    const first = clickOpener(m, choiceOpener);
    await m.send(first);
    await m.fire("sharing_draft_changed");
    const next = Array.from({length: refused || 1}, () => clickOpener(m, versionOpener));
    for (const message of next) await m.send(refused ? {...message, previewId: "old"} : message);
    assert.deepEqual(ack(String(first.actionToken)), [true]);
    assert.deepEqual(ack(String(next.at(-1)!.actionToken)), [!refused]);
    const shown = inspector(m);
    shown.view.dispose();
    m.holdPosts(false);
    assert.equal(m.doc.activeElement, m.doc.querySelector(refused ? choiceOpener : versionOpener));
    shown.close(); m.close();
  });
}

test("closing before the reply returns focuses the opener and protects a reopened subject", async () => {
  const reply = deferred<unknown>();
  const m = await mount(fakeClient({
    previewSharingPull: () => ({ok: true, ...namedPreview()}),
    sharingPreviewUnit: () => reply.promise,
  }));
  await preparePull(m); await selectReview(m, removalId);
  const selector = '#reviewTitle [data-ref-id="target-12cd"]';
  const open = m.send(clickOpener(m, selector));
  await turn(); m.sync();
  const shown = inspector(m);
  assert.equal(inspected().loading, true);
  shown.view.dispose(); m.sync();
  assert.equal(m.doc.activeElement, m.doc.querySelector(selector));
  await readChoice(m);
  const current = inspected();
  reply.resolve(heldReply(m.previewId()!)); await open;
  assert.equal(inspected(), current);
  shown.close(); m.close();
});

test("recreating the webview gives its pending openers a fresh token prefix", async () => {
  const old = await mount();
  await preparePull(old);
  const previous = clickOpener(old, choiceOpener);
  old.view.dispose(); old.close();
  await old.panel.open();
  const m = mountMainView(old.panel, old.fake, old.events);
  const current = clickOpener(m, choiceOpener);
  assert.notEqual(current.actionToken, previous.actionToken);
  const win = m.doc.defaultView!;
  win.dispatchEvent(new win.MessageEvent("message", {data: {type: "inspection_action", token: previous.actionToken, accepted: true}}));
  await readChoice(m);
  const shown = inspector(m);
  shown.view.dispose(); m.sync();
  assert.notEqual(m.doc.activeElement, m.doc.querySelector(choiceOpener));
  shown.close(); m.close();
});

for (const published of [true, false]) {
  test(`focus returns to the matching identity mode after the plan is rebuilt (published: ${published})`, async () => {
    const sub = (from: string, to: string) => ({family: "node", from, to, from_name: from, to_name: to, continues: true});
    const rows = [sub("common", "one"), sub("two", "common")];
    const m = await mount(fakeClient({previewSharingPull: () => ({ok: true, ...namedPreview({
      plan: {...namedPreview().plan, substitutions: rows.slice()},
    })})}));
    await preparePull(m);
    const selector = '#previewFacts [data-plan="substitutions"] [data-ref-id="common"]' +
      (published ? "[data-ref-published]" : ":not([data-ref-published])");
    const opener = m.doc.querySelector<HTMLElement>(selector)!;
    for (let node: HTMLElement | null = opener; node; node = node.parentElement) {
      if (node.tagName === "DETAILS") (node as HTMLDetailsElement).open = true;
    }
    await m.send(clickOpener(m, selector));
    const shown = inspector(m);
    rows.reverse();
    await m.send({type: "prepare_policy", policy: "lower"});
    const rebuilt = m.doc.querySelector<HTMLElement>(selector)!;
    assert.notEqual(rebuilt, opener);
    for (let node: HTMLElement | null = rebuilt; node; node = node.parentElement) {
      if (node.tagName === "DETAILS") (node as HTMLDetailsElement).open = true;
    }
    shown.view.dispose(); m.sync();
    assert.equal(m.doc.activeElement, rebuilt);
    m.close(); shown.close();
  });
}

test("a resolve cancels held acquisition while navigation and answers on a different row stay live", async () => {
  const resolving = deferred<unknown>();
  let count = 0;
  const m = await mountWithClientGate(fakeClient({
    resolveSharingPreview: (_o, _p, _id, answers) => ++count === 1 ? resolving.promise : {ok: true, ...pullPreview({preview_id: "second", answers})},
    sharingPreviewChoice: (_o, _p, id) => heldReply(id),
  }));
  await preparePull(m); await readChoice(m);
  const shown = inspector(m);
  const evidence = shown.doc.querySelector("[data-differing]")!;
  const gate = m.pauseClient(), pending = readRef(m, {actionToken: "before-answer"});
  const answer = m.send({type: "answer", choiceId: selectedId, answer: "workspace"});
  await turn(); m.sync(); shown.sync();
  assert.equal(shown.doc.querySelector("[data-preview-id]:not([aria-disabled='true'])"), null);
  gate.resolve(m.fake.client); await pending;
  assert.deepEqual(ack("before-answer"), [false]);
  assert.equal(inspected().retired, undefined);
  const decision = await selectReview(m, removalId);
  const radio = decision.querySelector<HTMLInputElement>('input[data-option="deleted"]')!;
  radio.click(); await m.forward();
  assert.equal(shown.doc.querySelector("[data-differing]"), evidence);
  resolving.resolve({ok: true, ...pullPreview({preview_id: "first", answers: {[selectedId]: "workspace"}})});
  await answer; shown.sync();
  assert.deepEqual(m.fake.lastCall("resolveSharingPreview")?.[4], {[selectedId]: "workspace", [removalId]: "deleted"});
  assert.ok(shown.doc.querySelector("[data-preview-id]:not([aria-disabled='true'])"));
  m.close(); shown.close();
});

for (const type of ["inspect_side", "inspect_unit"]) {
  test(`a native directory member opened from ${type} reads its checkpoint bytes`, async () => {
    const family = "record_directory", id = "dir", member = "evidence.tex";
    const m = await mount(fakeClient({sharingUnit: (origin_id, checkpoint_id, family, id, path) => ({
      origin_id, checkpoint_id, family, id, shape: path ? "file" : "directory",
      content: path ? {data: "member bytes", encoding: "utf-8"} : {members: [{path: member, size: 12, object: "a".repeat(64)}]},
    })}));
    await m.send({type, side: SIDE, checkpoint: C_COMPLETE, family, id});
    const shown = inspector(m);
    shown.doc.querySelector<HTMLButtonElement>("[data-inspect-member]")!.click(); await shown.forward();
    assert.deepEqual(m.fake.lastCall("sharingUnit")?.slice(1), [GROUP, C_COMPLETE, family, id, member]);
    assert.match(shown.text("inspectedContent"), /member bytes/);
    m.close(); shown.close();
  });
}

test("an explicit resolve retry invalidates the review revision captured immediately before it", async () => {
  const resolution = deferred<unknown>();
  let attempts = 0;
  const m = await mountWithClientGate(fakeClient({
    resolveSharingPreview: () => ++attempts === 1 ? refusal : resolution.promise,
  }));
  await preparePull(m);
  await m.send({type: "answer", choiceId: removalId, answer: "deleted"});
  assert.match(m.outcome("preview"), /Operation refused/);

  // The dirty preview disables new clicks. Exercise the deferred completion
  // with the revision of the refusal, so Retry alone can supersede it.
  const gate = m.pauseClient();
  const intent = m.panel["newIntent"]();
  const opening = m.panel["readPreviewUnit"](m.panel["preview"]!, "goal", "g", "Goal", false, intent);
  const retry = m.send({type: "resolve_answers"});
  await turn();
  assert.equal(attempts, 2);
  gate.reject(new Error("offline"));
  await opening;
  m.sync();
  assert.equal(m.outcome("preview"), "");
  resolution.resolve({ok: true, ...pullPreview({preview_id: "settled"})});
  await retry;
  assert.equal(m.outcome("preview"), "");
  m.close();
});

for (const selector of ["[data-preview-id][data-inspect-id]", "[data-preview-id][data-browse-checkpoint]"]) {
  test(`a focused held control survives the waiting transition and refuses activation: ${selector}`, async () => {
    const health = deferred<typeof DAEMON>();
    let waiting = false;
    const m = await mount(fakeClient({
      sharingPreviewChoice: (_o, _p, id) => heldReply(id),
      applySharingPull: () => ({...refusal, preview: pullPreview({preview_id: "replacement"})}),
      health: () => waiting ? health.promise : DAEMON,
    }));
    await preparePull(m); await readChoice(m);
    const shown = inspector(m);
    const button = shown.doc.querySelector<HTMLButtonElement>(selector)!;
    for (const fold of shown.doc.querySelectorAll("details")) fold.open = true;
    button.focus();
    assert.equal(shown.doc.activeElement, button);
    waiting = true;
    const applying = m.send({type: "apply"}); await turn(); shown.sync();
    assert.match(shown.text("inspectedContent"), /Refreshing the held comparison/);
    assert.equal(shown.doc.activeElement, button);
    assert.equal(button.disabled, false);
    assert.equal(button.getAttribute("aria-disabled"), "true");
    const count = shown.posted.length;
    button.click();
    for (const key of ["Enter", " "]) {
      for (const type of ["keydown", "keyup"]) {
        const event = new shown.doc.defaultView!.KeyboardEvent(type, {key, bubbles: true, cancelable: true});
        button.dispatchEvent(event);
        assert.equal(event.defaultPrevented, true);
      }
    }
    assert.equal(shown.posted.length, count);
    health.resolve(DAEMON); await applying;
    shown.close(); m.close();
  });
}

test("closing a kept copy leaves focus in place when its review title belongs to another choice", async () => {
  const preview = keptBoth({[selectedId]: "keep_both"});
  preview.plan.writes["node:node-ff66"] = {label: "Copy"};
  const m = await mount(fakeClient({previewSharingPull: () => ({ok: true, ...preview})}));
  await preparePull(m); await selectReview(m, selectedId);
  await m.send(clickOpener(m, '#reviewTitle [data-kept-both] [data-ref-id="node-ff66"]'));
  const shown = inspector(m);
  await selectReview(m, removalId);
  assert.equal(m.doc.querySelector('#reviewTitle [data-kept-both]'), null);
  const write = m.doc.querySelector<HTMLButtonElement>('[data-plan="writes"] [data-ref-id="node-ff66"]')!;
  assert.ok(write);
  for (let fold = write.closest("details"); fold; fold = fold.parentElement?.closest("details") ?? null) {
    fold.open = true;
  }
  const choice = m.choice(removalId)!;
  choice.focus();
  assert.equal(m.doc.activeElement, choice);
  shown.view.dispose(); m.sync();
  assert.equal(m.doc.activeElement, choice);
  shown.close(); m.close();
});

for (const field of ["entries", "members"]) {
  test(`directory choice compares the changed and missing members decided by ${field} beside the changed path`, async () => {
    const dir = {family: "record_directory", id: "dir", name: "Records"};
    const choice = {...pullPreview().choices[0], unit: dir, fields: ["path", field]};
    const row = (side: string, path: string, members: {path: string; object: string; size?: number}[]) =>
      heldRow(side, {path, members, label: path}, {...dir, shape: "directory"});
    const kept = {path: "same.tex", object: "c"};
    const rows = [
      row("workspace", "old", [{path: "edit.tex", object: "a", size: 2}, kept]),
      row(SIDE, "new", [{path: "edit.tex", object: "b", size: 3}, {path: "added.tex", object: "d"}, kept]),
    ];
    const m = await mount(fakeClient({
      previewSharingPull: () => ({ok: true, ...pullPreview({choices: [choice]})}),
      sharingPreviewChoice: (_o, _p, id) => heldReply(id, rows),
    }));
    await preparePull(m); await readChoice(m);
    const shown = inspector(m);
    const member = (name: string) => T.reviewMembers + " / " + name;
    assert.ok(shown.doc.querySelector('[data-differing="path"]'));
    assert.ok(shown.doc.querySelector(`[data-differing="${member("edit.tex")}"]`));
    const added = shown.doc.querySelector(`[data-differing="${member("added.tex")}"]`)!;
    assert.ok(added.querySelector('[data-column="0"] .sh-absent'));
    assert.match(added.querySelector('[data-column="1"]')!.textContent!, /"d"/);
    assert.ok(shown.doc.querySelector(`[data-agreeing-field="${member("same.tex")}"]`));
    assert.ok(shown.doc.querySelector('[data-undecided-field="label"]'));
    assert.equal(shown.doc.querySelector("[data-inspect-member]"), null);
    m.close(); shown.close();
  });
}
