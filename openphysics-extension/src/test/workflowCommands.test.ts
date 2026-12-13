import "./vscodeMock";
import { recorded, resetVscodeMock, responses, vscodeMock } from "./vscodeMock";

import assert from "node:assert/strict";
import test from "node:test";
import {
  composeSkillsCommand,
  setProviderCommand,
  setLabelsLockedCommand,
  toggleAgentFlagClearingCommand,
  toggleAutoNodeEditsCommand,
  toggleFlagRepairModeCommand,
} from "../panels/workflowCommands";
import type { BackendClient } from "../backendClient";

/** A daemon that is shutting down rejects rather than answering. */
function rejectingClient(): BackendClient {
  const fail = () => Promise.reject(new Error("socket hang up"));
  return {
    composeSkills: fail,
    updateProvider: fail,
    updateFlagRepairMode: fail,
    patchSetting: fail,
    updateAgentFlagClearing: fail,
    updateLabelsLocked: fail,
  } as unknown as BackendClient;
}

const writes: Array<{
  name: string;
  run: (client: BackendClient | undefined, refresh: () => Promise<void>) => Promise<void>;
}> = [
  { name: "composeSkills", run: (c, r) => composeSkillsCommand(c, r) },
  { name: "toggleFlagRepairMode", run: (c, r) => toggleFlagRepairModeCommand(c, undefined, r) },
  { name: "toggleAutoNodeEdits", run: (c, r) => toggleAutoNodeEditsCommand(c, undefined, r) },
  { name: "toggleAgentFlagClearing", run: (c, r) => toggleAgentFlagClearingCommand(c, undefined, r) },
  { name: "setLabelsLocked", run: (c, r) => setLabelsLockedCommand(c, true, r) },
];

for (const write of writes) {
  test(`${write.name} reports a failed write instead of rejecting`, async () => {
    // getClient no longer withholds a client while lifecycle work runs, so these
    // commands can now meet a daemon partway through shutting down. An
    // unhandled rejection would surface as an untitled command failure.
    resetVscodeMock();
    if (write.name === "toggleAgentFlagClearing") {
      responses.showWarningMessage.push("Enable and sweep");
    }
    let refreshed = false;

    await write.run(rejectingClient(), async () => {
      refreshed = true;
    });

    assert.equal(recorded.showErrorMessage.length, 1, "the user is told the write did not land");
    assert.match(String(recorded.showErrorMessage[0]?.[0]), /socket hang up/);
    assert.equal(refreshed, false, "a write that failed does not run its follow-up refresh");
  });
}

test("a provider change whose recompose fails is reported honestly and still refreshes", async () => {
  // Two durable writes. Announcing "the provider could not be set" after it was
  // set, and skipping the refresh, would leave the UI disagreeing with the
  // backend with nothing to prompt a correction.
  resetVscodeMock();
  responses.showQuickPick.push({ label: "Codex", provider: "codex" });
  const calls: string[] = [];
  const client = {
    updateProvider: async (provider: string) => {
      calls.push(`updateProvider:${provider}`);
      return {};
    },
    composeSkills: async () => {
      calls.push("composeSkills");
      throw new Error("compose blew up");
    },
  } as unknown as BackendClient;
  let refreshed = false;

  await setProviderCommand(client, async () => {
    refreshed = true;
  });

  assert.deepEqual(calls, ["updateProvider:codex", "composeSkills"]);
  assert.equal(refreshed, true, "the applied provider change is reflected in the UI");
  assert.equal(recorded.showErrorMessage.length, 1);
  const message = String(recorded.showErrorMessage[0]?.[0]);
  assert.match(message, /composing its skills failed/);
  assert.doesNotMatch(
    message,
    /Failed to set the OpenPhysics provider/,
    "a provider that was set is never reported as unset",
  );
});

test("a provider change that cannot be applied does not recompose or refresh", async () => {
  resetVscodeMock();
  responses.showQuickPick.push({ label: "Codex", provider: "codex" });
  const calls: string[] = [];
  const client = {
    updateProvider: async () => {
      calls.push("updateProvider");
      throw new Error("socket hang up");
    },
    composeSkills: async () => {
      calls.push("composeSkills");
      return {};
    },
  } as unknown as BackendClient;
  let refreshed = false;

  await setProviderCommand(client, async () => {
    refreshed = true;
  });

  assert.deepEqual(calls, ["updateProvider"], "a failed selection does not recompose");
  assert.equal(refreshed, false);
  assert.match(String(recorded.showErrorMessage[0]?.[0]), /Failed to set the OpenPhysics provider/);
});

test("dismissing the provider picker changes nothing", async () => {
  resetVscodeMock();
  responses.showQuickPick.push(undefined);
  const calls: string[] = [];
  const client = {
    updateProvider: async () => {
      calls.push("updateProvider");
      return {};
    },
  } as unknown as BackendClient;
  let refreshed = false;

  await setProviderCommand(client, async () => {
    refreshed = true;
  });

  assert.deepEqual(calls, []);
  assert.equal(refreshed, false);
  assert.equal(recorded.showErrorMessage.length, 0);
});

function recordingNotifications(order: string[]): () => void {
  const window = vscodeMock.window as unknown as Record<string, (...args: unknown[]) => unknown>;
  const info = window.showInformationMessage;
  const warning = window.showWarningMessage;
  window.showInformationMessage = (...args) => { order.push("information"); return info(...args); };
  window.showWarningMessage = (...args) => { order.push("warning"); return warning(...args); };
  return () => {
    window.showInformationMessage = info;
    window.showWarningMessage = warning;
  };
}

test("Set Provider shows the switch's setup result as soon as it answers, ahead of the compose", async () => {
  resetVscodeMock();
  responses.showQuickPick.push({ label: "Claude Code", provider: "claude_code" });
  const order: string[] = [];
  const lines: string[] = [];
  const client = {
    updateProvider: async () => {
      order.push("updateProvider");
      return {
        provider: "claude_code",
        provider_setup: {
          results: [{
            action_id: "create_mcp_config",
            message: "Updated .mcp.json with the OpenPhysics MCP server configuration.",
            changed_files: ["/project/.mcp.json"],
            metadata: {},
          }],
          error: null,
        },
      };
    },
    composeSkills: async () => {
      order.push("composeSkills");
      return { ok: true };
    },
  } as unknown as BackendClient;
  const restore = recordingNotifications(order);
  try {
    await setProviderCommand(client, async () => { order.push("refresh"); }, (line) => lines.push(line));
  } finally {
    restore();
  }
  assert.deepEqual(order, ["updateProvider", "information", "composeSkills", "refresh"]);
  assert.deepEqual(recorded.showInformationMessage, [[
    "Updated .mcp.json with the OpenPhysics MCP server configuration.",
    "Open details",
  ]]);
  assert.deepEqual(lines, [
    "OpenPhysics provider setup action create_mcp_config: Updated .mcp.json with the OpenPhysics MCP server configuration.",
    "Files written or removed:",
    "  /project/.mcp.json",
  ]);
});

test("Set Provider warns of a switch whose setup did not complete and appends its line, ahead of the compose", async () => {
  resetVscodeMock();
  responses.showQuickPick.push({ label: "Claude Code", provider: "claude_code" });
  const order: string[] = [];
  const lines: string[] = [];
  const client = {
    updateProvider: async () => {
      order.push("updateProvider");
      return { provider: "claude_code", provider_setup: { results: [], error: ".mcp.json is not JSON." } };
    },
    composeSkills: async () => {
      order.push("composeSkills");
      return { ok: true };
    },
  } as unknown as BackendClient;
  const restore = recordingNotifications(order);
  try {
    await setProviderCommand(client, async () => { order.push("refresh"); }, (line) => lines.push(line));
  } finally {
    restore();
  }
  assert.deepEqual(order, ["updateProvider", "warning", "composeSkills", "refresh"]);
  assert.deepEqual(recorded.showWarningMessage, [[
    "The provider changed, but its setup did not complete: .mcp.json is not JSON.",
  ]]);
  assert.deepEqual(lines, ["OpenPhysics provider switch: the setup did not complete: .mcp.json is not JSON."]);
});

test("a write reports the disconnected engine before attempting anything", async () => {
  resetVscodeMock();
  let refreshed = false;

  await setLabelsLockedCommand(undefined, true, async () => {
    refreshed = true;
  });

  assert.equal(recorded.showErrorMessage.length, 1);
  assert.match(String(recorded.showErrorMessage[0]?.[0]), /not connected/);
  assert.equal(refreshed, false);
});

test("a successful write still refreshes and reports success", async () => {
  resetVscodeMock();
  const calls: string[] = [];
  const client = {
    updateLabelsLocked: async (enabled: boolean) => {
      calls.push(`updateLabelsLocked:${enabled}`);
      return {};
    },
  } as unknown as BackendClient;
  let refreshed = false;

  await setLabelsLockedCommand(client, true, async () => {
    refreshed = true;
  });

  assert.deepEqual(calls, ["updateLabelsLocked:true"]);
  assert.equal(refreshed, true);
  assert.equal(recorded.showErrorMessage.length, 0);
});

for (const [scenario, workflow, response, expected, warning] of [
  ["turning on asks before writing", { auto_flag_clearing: false }, "Enable and sweep", [true], true],
  ["declining leaves clearing off", { auto_flag_clearing: false }, undefined, [], true],
  ["turning off writes without asking", { auto_flag_clearing: true }, undefined, [false], false],
  ["turning the leaf on under Full auto asks nothing", { full_auto: true, auto_flag_clearing: false }, undefined, [true], false],
] as const) {
  test(`palette flag-clearing toggle: ${scenario}`, async () => {
    resetVscodeMock();
    responses.showWarningMessage.push(response);
    const writes: boolean[] = [];
    let reads = 0;
    let refreshes = 0;
    const client = {
      settings: async () => { reads++; return { workflow }; },
      updateAgentFlagClearing: async (enabled: boolean) => {
        assert.equal(recorded.showWarningMessage.length, warning ? 1 : 0);
        writes.push(enabled);
        return {};
      },
    } as unknown as BackendClient;
    await toggleAgentFlagClearingCommand(client, { workflow }, async () => { refreshes++; });
    assert.deepEqual(writes, expected);
    assert.equal(reads, workflow.auto_flag_clearing ? 0 : 1);
    assert.equal(refreshes, expected.length);
    assert.deepEqual(recorded.showWarningMessage.map(args => args[0]), warning ? ["Allow agents to clear flags?"] : []);
  });
}

test("the palette toggle shows the notice for flags cleared by its sweep", async () => {
  resetVscodeMock();
  responses.showWarningMessage.push("Enable and sweep");
  const client = {
    settings: async () => ({ workflow: {} }),
    updateAgentFlagClearing: async (enabled: boolean) => {
      assert.equal(enabled, true);
      return { agent_flag_clearing_sweep: { cleared: ["A", "B"] } };
    },
  } as unknown as BackendClient;
  let refreshed = false;
  await toggleAgentFlagClearingCommand(client, { workflow: {} }, async () => { refreshed = true; });
  assert.deepEqual(recorded.showInformationMessage, [["Cleared 2 flag(s) from standing review judgments: A, B"]]);
  assert.equal(refreshed, true);
});
