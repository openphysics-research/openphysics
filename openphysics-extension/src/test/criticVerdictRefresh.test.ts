import { recorded, resetVscodeMock, vscodeMock } from "./vscodeMock";

import { strict as assert } from "node:assert";
import * as fs from "node:fs";
import * as path from "node:path";
import test from "node:test";
import type * as vscode from "vscode";

import { ExtensionEventPolicyController, LifecycleTaskRunner } from "../extensionCore";
import { NodeInspectorPanel } from "../panels/nodeInspectorPanel";

/**
 * A Critic's verdict comes to stand when its round closes, a write that moves
 * the `briefs` revision alone. No panel showing a draft subscribes to that
 * channel: the verdict reaches an open view through the daemon's
 * `state_changed`, the host's refresh it schedules, and that refresh's fan-out
 * to the graph viewer and the Node Inspector. These are the host's links.
 */

const source = fs.readFileSync(path.join(process.cwd(), "src", "extension.ts"), "utf8");

function section(start: string, end: string): string {
  const from = source.indexOf(start);
  const to = source.indexOf(end, from + start.length);
  assert.notEqual(from, -1, `missing source marker: ${start}`);
  assert.notEqual(to, -1, `missing source marker: ${end}`);
  return source.slice(from, to);
}

type Post = { type: string; [key: string]: unknown };

function draftDetail(verdicts: unknown[]): Record<string, unknown> {
  return {
    node: { label: "draft:PLAN", status: "prenode", description: "A plan", content: "I(s)", tags: [] },
    draft_handle: "draft:PLAN",
    draft_resolution_state: "open",
    critic_verdicts: verdicts,
  };
}

test("the inspector reads its draft again on a refresh and posts it once it carries a verdict", async () => {
  resetVscodeMock();
  let detail = draftDetail([]);
  const reads: string[] = [];
  const client = {
    node: async (label: string) => {
      reads.push(label);
      return structuredClone(detail);
    },
    blame: async () => undefined,
    nodeContext: async () => undefined,
    settings: async () => ({ workflow: {} }),
    listProposals: async () => [],
  };
  const panel = new NodeInspectorPanel(
    { extensionUri: vscodeMock.Uri.file("/tmp") } as unknown as vscode.ExtensionContext,
    async () => client as never,
    () => undefined,
    () => undefined,
    () => undefined,
  );
  await panel.open("draft:PLAN");
  await recorded.webviewPanels.at(-1)!.__receive({ type: "ready" });
  const nodePosts = (): Post[] => (recorded.posted as Post[]).filter((post) => post.type === "node");
  const before = nodePosts().length;
  assert.ok(before > 0);

  await panel.refresh();
  assert.equal(nodePosts().length, before, "an unchanged draft is not posted again");

  const standing = {
    critic_role_set: "calculator-critic", round: 0, verdict: "NOISSUE", feedback: "fine",
    suggested_diff: null, created_at: "2026-11-28T14:05:00Z", counts: true, approved: true,
  };
  detail = draftDetail([standing]);
  const readsBefore = reads.length;
  await panel.refresh();
  assert.ok(reads.length > readsBefore, "the refresh reads the detail again");
  assert.equal(nodePosts().length, before + 1);
  assert.deepEqual((nodePosts().at(-1)!.detail as Record<string, unknown>).critic_verdicts, [standing]);
});

test("the host's refresh follows state_changed and fans out to the graph viewer and the inspector", async () => {
  assert.match(
    section("function ensureEventRegistry", "function scheduleAmbientRefresh"),
    /eventRegistry\.subscribe\("state_changed", \(\) => eventPolicy\?\.stateChanged\(\)\)/,
  );
  assert.match(
    section("eventPolicy = new ExtensionEventPolicyController({", "invalidateHostState:"),
    /scheduleAmbientRefresh,/,
  );
  let scheduled = 0;
  const noop = () => undefined;
  new ExtensionEventPolicyController({
    scheduleAmbientRefresh: () => { scheduled += 1; },
    invalidateHostState: noop,
    scheduleHostState: noop,
    invalidateAmbientDiagnostics: noop,
    invalidateAllDiagnostics: noop,
    scheduleAmbientDiagnostics: noop,
    scheduleAllDiagnostics: noop,
    prepareSettingsFast: noop,
    prepareSkillLibraryFast: noop,
  }).stateChanged();
  assert.equal(scheduled, 1, "state_changed schedules the ambient refresh");

  const ambient = section("function scheduleAmbientRefresh", "function clearRefreshTimer");
  assert.match(ambient, /runWithLifecycleHostScheduleSuppressed\(refresh\)/);
  assert.match(ambient, /: refresh\(\)\);/);
  assert.match(section("async function refresh(", "async function doRefresh"), /await lifecycleRunner\.requestRefresh\(\)/);
  assert.match(source, /const lifecycleRunner = new LifecycleTaskRunner<boolean>\(doRefresh\);/);
  let ran = 0;
  await new LifecycleTaskRunner<boolean>(async () => { ran += 1; }).requestRefresh();
  assert.equal(ran, 1, "a requested refresh runs the task it was built on");

  const fanOut = section("async function doRefresh", "function publishHostState");
  assert.match(fanOut, /runPanelFanout\(\(\) => graphPanel\?\.refresh\(\)/);
  assert.match(fanOut, /runPanelFanout\(\(\) => nodeInspectorPanel\?\.refresh\(\)/);
});
