import test from "node:test";
import assert from "node:assert/strict";
import { SKILL_COMMAND_PREFIX, TARGET_STATE_HOVERS, skillCommandPrefix } from "../vocabLabels";
import type { ProviderCapabilitiesResponse } from "../types";

test("target hovers describe lifecycle states independently of dispatch and review", () => {
  assert.equal(TARGET_STATE_HOVERS.queued, "The orchestrator has queued the target.");
  assert.equal(TARGET_STATE_HOVERS.inflight, "The target has entered its work loop.");
  assert.equal(TARGET_STATE_HOVERS.completed, "Marked completed. Completed targets leave the active set.");
});

function served(provider: string | null, prefix?: string): ProviderCapabilitiesResponse {
  return {
    provider,
    capabilities: prefix === undefined ? {} : { skill_command_prefix: prefix },
    setup_actions: [],
  };
}

test("the fallback table spells OpenCode's prefix as the OpenCode 2 mention", () => {
  assert.equal(SKILL_COMMAND_PREFIX.opencode, "@");
  assert.equal(skillCommandPrefix("opencode"), "@");
  assert.equal(skillCommandPrefix("claude_code"), "/");
  assert.equal(skillCommandPrefix("codex"), "$");
  assert.equal(skillCommandPrefix(null), "");
  assert.equal(skillCommandPrefix("nobody"), "");
});

test("the served prefix wins when it is for the provider being rendered", () => {
  // An OpenCode 1 install serves the slash command.
  assert.equal(skillCommandPrefix("opencode", served("opencode", "/")), "/");
  assert.equal(skillCommandPrefix("opencode", served("opencode", "@")), "@");
});

test("a served prefix for another provider is not used", () => {
  // A wizard draft choosing OpenCode while the daemon still serves Codex.
  assert.equal(skillCommandPrefix("opencode", served("codex", "$")), "@");
  assert.equal(skillCommandPrefix("claude_code", served("opencode", "/")), "/");
  assert.equal(skillCommandPrefix("opencode", served(null, "/")), "@");
});

test("an empty or absent served prefix falls through to the table", () => {
  // An older daemon serves no prefix at all.
  assert.equal(skillCommandPrefix("opencode", served("opencode")), "@");
  assert.equal(skillCommandPrefix("opencode", served("opencode", "")), "@");
  assert.equal(skillCommandPrefix("opencode", undefined), "@");
  assert.equal(skillCommandPrefix("opencode", null), "@");
});
