import test from "node:test";
import assert from "node:assert/strict";
import { BackendClient } from "../backendClient";

/**
 * One client method per sharing route (`daemon-api-contract.md` §Sharing):
 * each reaches its route with the method, query and body the contract names,
 * and hands back the route's answer as it came.
 */

interface Observed {
  method: string;
  path: string;
  query: Record<string, string>;
  body: unknown;
  contentType: string | null;
}

function recordingClient(answer: unknown): { client: BackendClient; seen: Observed[] } {
  const seen: Observed[] = [];
  const client = new BackendClient("http://openphysics.test", {
    fetchImpl: async (input, init) => {
      const url = new URL(String(input));
      seen.push({
        method: String(init?.method),
        path: url.pathname,
        query: Object.fromEntries(url.searchParams.entries()),
        body: init?.body === undefined ? undefined : JSON.parse(String(init.body)),
        contentType: new Headers(init?.headers).get("content-type"),
      });
      return new Response(JSON.stringify(answer), { status: 200 });
    },
  });
  return { client, seen };
}

const ORIGIN = "origin-3f9c1a7b04e2d856";
const CHECKPOINT = "a".repeat(64);

const ROUTES: Array<{
  name: string;
  call: (client: BackendClient) => Promise<unknown>;
  method: string;
  path: string;
  query?: Record<string, string>;
  body?: unknown;
}> = [
  { name: "contents", call: c => c.sharingContents(ORIGIN, CHECKPOINT), method: "GET", path: `/sharing/origins/${ORIGIN}/checkpoints/${CHECKPOINT}/contents` },
  { name: "workspace unit", call: c => c.sharingWorkspaceUnit("node", "node-test"), method: "GET", path: "/sharing/workspace/unit", query: { family: "node", id: "node-test" } },
  { name: "push attempts", call: c => c.sharingPushAttempts(ORIGIN), method: "GET", path: `/sharing/origins/${ORIGIN}/push-attempts` },
  { name: "rebind", call: c => c.rebindSharingOrigin(ORIGIN, "/data/moved"), method: "POST", path: `/sharing/origins/${ORIGIN}/rebind`, body: { folder: "/data/moved" } },
  { name: "resolve pull", call: c => c.resolveSharingPreview(ORIGIN, "pull", "prev-test", { choice: "workspace" }), method: "POST", path: `/sharing/origins/${ORIGIN}/pull/resolve`, body: { preview_id: "prev-test", choices: { choice: "workspace" } } },
  { name: "resolve move base", call: c => c.resolveSharingPreview(ORIGIN, "move_base", "prev-test", {}), method: "POST", path: `/sharing/origins/${ORIGIN}/move-base/resolve`, body: { preview_id: "prev-test", choices: {} } },
  { name: "preview choice", call: c => c.sharingPreviewChoice(ORIGIN, "pull", "prev-test", "unit:node:example"), method: "GET", path: `/sharing/origins/${ORIGIN}/pull/choice`, query: { preview_id: "prev-test", choice_id: "unit:node:example" } },
  { name: "move-base choice", call: c => c.sharingPreviewChoice(ORIGIN, "move_base", "prev-test", "unit:node:example"), method: "GET", path: `/sharing/origins/${ORIGIN}/move-base/choice`, query: { preview_id: "prev-test", choice_id: "unit:node:example" } },
  { name: "preview unit", call: c => c.sharingPreviewUnit(ORIGIN, "pull", "prev-test", "restricted_literature_entry", "arxiv:2501.00009", false), method: "GET", path: `/sharing/origins/${ORIGIN}/pull/choice`, query: { preview_id: "prev-test", family: "restricted_literature_entry", id: "arxiv:2501.00009" } },
  { name: "move-base published unit", call: c => c.sharingPreviewUnit(ORIGIN, "move_base", "prev-test", "literature_entry", "texkey:Sub:2025", true), method: "GET", path: `/sharing/origins/${ORIGIN}/move-base/choice`, query: { preview_id: "prev-test", family: "literature_entry", id: "texkey:Sub:2025", published: "true" } },
  { name: "directory member", call: c => c.sharingUnit(ORIGIN, CHECKPOINT, "record_directory", "report-test", "derivation.txt"), method: "GET", path: `/sharing/origins/${ORIGIN}/checkpoints/${CHECKPOINT}/unit`, query: { family: "record_directory", id: "report-test", member: "derivation.txt" } },
  { name: "origins", call: (c) => c.sharingOrigins(), method: "GET", path: "/sharing/origins" },
  {
    name: "checkpoints",
    call: (c) => c.sharingCheckpoints(ORIGIN),
    method: "GET",
    path: `/sharing/origins/${ORIGIN}/checkpoints`,
  },
  {
    name: "checkpoint",
    call: (c) => c.sharingCheckpoint(ORIGIN, CHECKPOINT),
    method: "GET",
    path: `/sharing/origins/${ORIGIN}/checkpoints/${CHECKPOINT}`,
  },
  {
    name: "unit",
    call: (c) => c.sharingUnit(ORIGIN, CHECKPOINT, "research_file", '[{"kind":"project"},"a b.tex"]'),
    method: "GET",
    path: `/sharing/origins/${ORIGIN}/checkpoints/${CHECKPOINT}/unit`,
    query: { family: "research_file", id: '[{"kind":"project"},"a b.tex"]' },
  },
  {
    name: "draft",
    call: (c) => c.sharingDraft(ORIGIN),
    method: "GET",
    path: `/sharing/origins/${ORIGIN}/draft`,
  },
  {
    name: "diff",
    call: (c) => c.sharingDiff("workspace", `${ORIGIN}:${CHECKPOINT}`),
    method: "GET",
    path: "/sharing/diff",
    query: { left: "workspace", right: `${ORIGIN}:${CHECKPOINT}` },
  },
  {
    name: "create",
    call: (c) =>
      c.createSharingOrigin({ folder: "/data/group", label: "Group", audience: "collaborators" }),
    method: "POST",
    path: "/sharing/origins/create",
    body: { folder: "/data/group", label: "Group", audience: "collaborators" },
  },
  {
    name: "attach",
    call: (c) => c.attachSharingOrigin("/data/group"),
    method: "POST",
    path: "/sharing/origins/attach",
    body: { folder: "/data/group" },
  },
  {
    name: "detach",
    call: (c) => c.detachSharingOrigin(ORIGIN),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/detach`,
    body: undefined,
  },
  {
    name: "scope",
    call: (c) => c.selectSharingScope(ORIGIN, ["user_notes"]),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/scope`,
    body: { scope: ["user_notes"] },
  },
  {
    name: "pull preview",
    call: (c) => c.previewSharingPull(ORIGIN, CHECKPOINT),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/pull/preview`,
    body: { checkpoint: CHECKPOINT },
  },
  {
    name: "pull preview, revisit",
    call: (c) => c.previewSharingPull(ORIGIN, CHECKPOINT, true),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/pull/preview`,
    body: { checkpoint: CHECKPOINT, revisit: true },
  },
  {
    name: "pull",
    call: (c) => c.applySharingPull(ORIGIN, "prev-1", { "unit:node:node-a": "keep_both" }),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/pull`,
    body: { preview_id: "prev-1", choices: { "unit:node:node-a": "keep_both" } },
  },
  {
    name: "pull preview under a policy",
    call: (c) => c.previewSharingPull(ORIGIN, CHECKPOINT, false, { policy: "lower" }),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/pull/preview`,
    body: { checkpoint: CHECKPOINT, policy: "lower" },
  },
  {
    name: "pull preview, revisit, preferring a source",
    call: (c) =>
      c.previewSharingPull(ORIGIN, CHECKPOINT, true, {
        policy: "prefer_source",
        prefer_source: `${ORIGIN}:${CHECKPOINT}`,
      }),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/pull/preview`,
    body: {
      checkpoint: CHECKPOINT,
      revisit: true,
      policy: "prefer_source",
      prefer_source: `${ORIGIN}:${CHECKPOINT}`,
    },
  },
  {
    name: "move-base preview",
    call: (c) => c.previewSharingMoveBase(ORIGIN, CHECKPOINT),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/move-base/preview`,
    body: { checkpoint: CHECKPOINT },
  },
  {
    name: "move-base preview under a policy",
    call: (c) => c.previewSharingMoveBase(ORIGIN, CHECKPOINT, { policy: "individual" }),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/move-base/preview`,
    body: { checkpoint: CHECKPOINT, policy: "individual" },
  },
  {
    name: "move-base",
    call: (c) => c.applySharingMoveBase(ORIGIN, "prev-2", {}),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/move-base`,
    body: { preview_id: "prev-2", choices: {} },
  },
  {
    name: "pull, loading a modified database",
    call: (c) => c.applySharingPull(ORIGIN, "prev-1", {}, "r1", true),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/pull`,
    body: { preview_id: "prev-1", choices: {}, load_modified: true, client_request_id: "r1" },
  },
  {
    name: "move-base, loading a modified database",
    call: (c) => c.applySharingMoveBase(ORIGIN, "prev-2", {}, undefined, true),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/move-base`,
    body: { preview_id: "prev-2", choices: {}, load_modified: true },
  },
  {
    name: "restore, loading a modified database",
    call: (c) => c.restoreSharingWorkspace("/data/personal", CHECKPOINT, undefined, true),
    method: "POST",
    path: "/sharing/restore-workspace",
    body: { folder: "/data/personal", checkpoint: CHECKPOINT, load_modified: true },
  },
  {
    name: "push preview",
    call: (c) => c.previewSharingPush(ORIGIN, "Ada"),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/push/preview`,
    body: { collaborator_name: "Ada" },
  },
  {
    name: "push preview with a scope",
    call: (c) => c.previewSharingPush(ORIGIN, "Ada", []),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/push/preview`,
    body: { collaborator_name: "Ada", scope: [] },
  },
  {
    name: "push preview with a label and a message",
    call: (c) => c.previewSharingPush(ORIGIN, "Ada", undefined, { label: "Two-loop", message: "Agrees." }),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/push/preview`,
    body: { collaborator_name: "Ada", label: "Two-loop", message: "Agrees." },
  },
  {
    name: "note, one field",
    call: (c) => c.setSharingNote(ORIGIN, CHECKPOINT, "Grace", { message: "Revised." }),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/checkpoints/${CHECKPOINT}/note`,
    body: { collaborator_name: "Grace", message: "Revised." },
  },
  {
    name: "note, a field cleared beside one set",
    call: (c) => c.setSharingNote(ORIGIN, CHECKPOINT, "Grace", { label: "", message: "M" }),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/checkpoints/${CHECKPOINT}/note`,
    body: { collaborator_name: "Grace", label: "", message: "M" },
  },
  {
    name: "push",
    call: (c) => c.confirmSharingPush(ORIGIN, "push-1"),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/push`,
    body: { attempt_id: "push-1" },
  },
  {
    name: "restore",
    call: (c) => c.restoreSharingWorkspace("/data/personal", CHECKPOINT),
    method: "POST",
    path: "/sharing/restore-workspace",
    body: { folder: "/data/personal", checkpoint: CHECKPOINT },
  },
  // Each operation carrying the request id its progress snapshot echoes.
  {
    name: "pull preview carrying a request id",
    call: (c) => c.previewSharingPull(ORIGIN, CHECKPOINT, false, {}, "r1"),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/pull/preview`,
    body: { checkpoint: CHECKPOINT, client_request_id: "r1" },
  },
  {
    name: "pull carrying a request id",
    call: (c) => c.applySharingPull(ORIGIN, "prev-1", {}, "r1"),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/pull`,
    body: { preview_id: "prev-1", choices: {}, client_request_id: "r1" },
  },
  {
    name: "move-base preview carrying a request id",
    call: (c) => c.previewSharingMoveBase(ORIGIN, CHECKPOINT, { policy: "lower" }, "r1"),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/move-base/preview`,
    body: { checkpoint: CHECKPOINT, policy: "lower", client_request_id: "r1" },
  },
  {
    name: "move-base carrying a request id",
    call: (c) => c.applySharingMoveBase(ORIGIN, "prev-2", {}, "r1"),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/move-base`,
    body: { preview_id: "prev-2", choices: {}, client_request_id: "r1" },
  },
  {
    name: "push preview carrying a request id",
    call: (c) => c.previewSharingPush(ORIGIN, "Ada", undefined, {}, "r1"),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/push/preview`,
    body: { collaborator_name: "Ada", client_request_id: "r1" },
  },
  {
    name: "push carrying a request id",
    call: (c) => c.confirmSharingPush(ORIGIN, "push-1", "r1"),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/push`,
    body: { attempt_id: "push-1", client_request_id: "r1" },
  },
  {
    name: "restore carrying a request id",
    call: (c) => c.restoreSharingWorkspace("/data/personal", CHECKPOINT, "r1"),
    method: "POST",
    path: "/sharing/restore-workspace",
    body: { folder: "/data/personal", checkpoint: CHECKPOINT, client_request_id: "r1" },
  },
  {
    name: "diff carrying a request id",
    call: (c) => c.sharingDiff("workspace", `${ORIGIN}:${CHECKPOINT}`, "r1"),
    method: "GET",
    path: "/sharing/diff",
    query: { left: "workspace", right: `${ORIGIN}:${CHECKPOINT}`, client_request_id: "r1" },
  },
  {
    name: "pull resolve carrying a request id",
    call: (c) => c.resolveSharingPreview(ORIGIN, "pull", "prev-1", { choice: "workspace" }, "r1"),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/pull/resolve`,
    body: { preview_id: "prev-1", choices: { choice: "workspace" }, client_request_id: "r1" },
  },
  {
    name: "move-base resolve carrying a request id",
    call: (c) => c.resolveSharingPreview(ORIGIN, "move_base", "prev-2", {}, "r1"),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/move-base/resolve`,
    body: { preview_id: "prev-2", choices: {}, client_request_id: "r1" },
  },
  // A preview the panel sets aside is dropped from the daemon's memory.
  {
    name: "pull discard",
    call: (c) => c.discardSharingPreview(ORIGIN, "pull", "prev-1"),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/pull/discard`,
    body: { preview_id: "prev-1" },
  },
  {
    name: "move-base discard",
    call: (c) => c.discardSharingPreview(ORIGIN, "move_base", "prev-2"),
    method: "POST",
    path: `/sharing/origins/${ORIGIN}/move-base/discard`,
    body: { preview_id: "prev-2" },
  },
];

for (const route of ROUTES) {
  test(`the sharing ${route.name} call reaches its route as the contract names it`, async () => {
    const answer = { ok: true, marker: route.name };
    const { client, seen } = recordingClient(answer);
    const result = await route.call(client);
    assert.equal(seen.length, 1);
    const [request] = seen;
    assert.equal(request.method, route.method);
    assert.equal(request.path, route.path);
    assert.deepEqual(request.query, route.query ?? {});
    assert.deepEqual(request.body, route.body);
    assert.equal(request.contentType, route.body === undefined ? null : "application/json");
    assert.deepEqual(result, answer);
  });
}

for (const route of ROUTES) {
  test(`the sharing ${route.name} call waits 600 s before it gives up`, async (t) => {
    // Every sharing route reads an origin folder and the operations
    // materialize; the headless CLI gives the same family 600 s.
    t.mock.timers.enable({ apis: ["setTimeout"] });
    let signal: AbortSignal | undefined;
    const client = new BackendClient("http://openphysics.test", {
      timeoutMs: 5,
      fetchImpl: async (_input, init) => {
        signal = init?.signal as AbortSignal | undefined;
        return new Promise<Response>((_resolve, reject) => {
          signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")), {
            once: true,
          });
        });
      },
    });
    const outcome = route.call(client).then(
      () => "answered",
      () => "aborted"
    );
    await new Promise((resolve) => setImmediate(resolve));
    t.mock.timers.tick(599_999);
    assert.equal(signal?.aborted, false, "still waiting just short of 600 s");
    t.mock.timers.tick(1);
    assert.equal(signal?.aborted, true, "given up at 600 s");
    assert.equal(await outcome, "aborted");
  });
}

test("the sharing progress call reads its origin's snapshot under the poll timeout", async (t) => {
  const snapshot = { active: true, operation: "push", stage: "verifying", done: 1, total: 2 };
  const { client, seen } = recordingClient(snapshot);
  assert.deepEqual(await client.sharingProgress(ORIGIN), snapshot);
  assert.deepEqual(seen, [
    { method: "GET", path: `/sharing/origins/${ORIGIN}/progress`, query: {}, body: undefined, contentType: null },
  ]);

  // A lock-free snapshot the daemon answers at once: a poll that has not
  // answered in five seconds is one to skip, as the import poll's is.
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let signal: AbortSignal | undefined;
  const waiting = new BackendClient("http://openphysics.test", {
    fetchImpl: async (_input, init) => {
      signal = init?.signal as AbortSignal | undefined;
      return new Promise<Response>((_resolve, reject) => {
        signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")), {
          once: true,
        });
      });
    },
  });
  const outcome = waiting.sharingProgress(ORIGIN).then(
    () => "answered",
    () => "aborted"
  );
  await new Promise((resolve) => setImmediate(resolve));
  t.mock.timers.tick(4_999);
  assert.equal(signal?.aborted, false);
  t.mock.timers.tick(1);
  assert.equal(signal?.aborted, true);
  assert.equal(await outcome, "aborted");
});

test("every sharing route the contract lists has its call", () => {
  // The routes of daemon-api-contract.md §Sharing, by method and path shape;
  // the revisit, scoped and request-id variants above ride routes already
  // listed, and the progress read has its own test.
  const shapes = new Set(
    [...ROUTES, { method: "GET", path: `/sharing/origins/${ORIGIN}/progress` }].map(
      (route) => `${route.method} ${route.path.replace(ORIGIN, "{origin_id}").replace(CHECKPOINT, "{checkpoint_id}")}`
    )
  );
  assert.deepEqual([...shapes].sort(), [
    "GET /sharing/diff",
    "GET /sharing/origins",
    "GET /sharing/origins/{origin_id}/checkpoints",
    "GET /sharing/origins/{origin_id}/checkpoints/{checkpoint_id}",
    "GET /sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/contents",
    "GET /sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/unit",
    "GET /sharing/origins/{origin_id}/draft",
    "GET /sharing/origins/{origin_id}/move-base/choice",
    "GET /sharing/origins/{origin_id}/progress",
    "GET /sharing/origins/{origin_id}/pull/choice",
    "GET /sharing/origins/{origin_id}/push-attempts",
    "GET /sharing/workspace/unit",
    "POST /sharing/origins/attach",
    "POST /sharing/origins/create",
    "POST /sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/note",
    "POST /sharing/origins/{origin_id}/detach",
    "POST /sharing/origins/{origin_id}/move-base",
    "POST /sharing/origins/{origin_id}/move-base/discard",
    "POST /sharing/origins/{origin_id}/move-base/preview",
    "POST /sharing/origins/{origin_id}/move-base/resolve",
    "POST /sharing/origins/{origin_id}/pull",
    "POST /sharing/origins/{origin_id}/pull/discard",
    "POST /sharing/origins/{origin_id}/pull/preview",
    "POST /sharing/origins/{origin_id}/pull/resolve",
    "POST /sharing/origins/{origin_id}/push",
    "POST /sharing/origins/{origin_id}/push/preview",
    "POST /sharing/origins/{origin_id}/rebind",
    "POST /sharing/origins/{origin_id}/scope",
    "POST /sharing/restore-workspace",
  ]);
});

test("a sharing refusal comes back as the route answered it, not as a thrown error", async () => {
  const refusal = { ok: false, errors: [{ message: "A Push of this origin is in flight." }] };
  const { client } = recordingClient(refusal);
  assert.deepEqual(await client.selectSharingScope(ORIGIN, []), refusal);
});
