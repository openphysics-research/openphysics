import assert from "node:assert/strict";
import test from "node:test";
import type { HostStateCompleted, HostStateValue } from "../hostStateCoordinator";
import { ExtensionState } from "../state";

const applicability = {
  initializedResearchProject: true,
  authoringMode: false,
};

function value(id: string): HostStateValue {
  return {
    readiness: {
      project_root: `/workspace/${id}`,
      provider: null,
      overall_status: "ready",
      checks: [{
        id,
        label: id,
        status: "ready",
        severity: "info",
        message: "ready",
      }],
      setup_actions: [],
    },
    capabilities: [{
      capability_id: id,
      display_name: id,
      enabled: true,
      available: true,
    }],
  };
}

test("host publication retains same-generation last-good across fast state and transient errors", () => {
  const state = new ExtensionState();
  const hostValue = value("good");
  state.publishHostState({
    type: "result",
    connectionGeneration: "generation-1",
    applicability,
    epoch: 1,
    value: hostValue,
    completedAt: 100,
    cacheHit: false,
  });
  const completed: HostStateCompleted = {
    connectionGeneration: "generation-1",
    applicability,
    epoch: 1,
    completedAt: 100,
    value: hostValue,
  };

  state.update({ connected: true, settings: { provider: "codex" } });
  assert.equal(state.snapshot().host.current, true);
  assert.equal(state.snapshot().readiness[0]?.id, "good");

  state.publishHostState({
    type: "loading",
    connectionGeneration: "generation-1",
    applicability,
    epoch: 2,
    revalidating: false,
    stale: true,
    lastGood: completed,
  });
  assert.equal(state.snapshot().host.loading, true);
  assert.equal(state.snapshot().host.stale, true);
  assert.equal(state.snapshot().capabilities[0]?.capability_id, "good");

  state.publishHostState({
    type: "error",
    connectionGeneration: "generation-1",
    applicability,
    epoch: 2,
    error: new Error("temporary failure"),
    stale: true,
    lastGood: completed,
  });
  assert.equal(state.snapshot().host.loading, false);
  assert.equal(state.snapshot().host.stale, true);
  assert.equal(state.snapshot().host.error, "temporary failure");
  assert.equal(state.snapshot().host.readiness?.project_root, "/workspace/good");
});

test("generation/applicability transitions and disconnect clear slow values", () => {
  const state = new ExtensionState();
  state.publishHostState({
    type: "result",
    connectionGeneration: "generation-1",
    applicability,
    epoch: 1,
    value: value("old"),
    completedAt: 100,
    cacheHit: false,
  });

  state.publishHostState({
    type: "stale",
    reason: "scope-changed",
    connectionGeneration: "generation-2",
    applicability: { ...applicability, initializedResearchProject: false },
    epoch: 2,
    lastGood: undefined,
  });
  assert.equal(state.snapshot().host.current, false);
  assert.equal(state.snapshot().host.readiness, undefined);
  assert.deepEqual(state.snapshot().readiness, []);
  assert.deepEqual(state.snapshot().capabilities, []);

  state.publishHostState({
    type: "disconnected",
    connectionGeneration: "disconnected",
    applicability: { ...applicability, initializedResearchProject: false },
    epoch: 3,
  });
  assert.equal(state.snapshot().host.disconnected, true);
  assert.equal(state.snapshot().host.stale, false);
});
