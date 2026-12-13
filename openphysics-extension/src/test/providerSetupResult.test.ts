// Importing the vscode double first installs the `require("vscode")` hook before
// providerSetupResult (which imports vscode) is loaded below.
import { recorded, resetVscodeMock, responses, vscodeMock } from "./vscodeMock";
import {
  confirmSetupAction,
  notificationText,
  OPEN_DETAILS_ACTION,
  SETUP_ACTION_COMPLETED_MESSAGE,
  setupResultReport,
  setupResultToShow,
  showProviderSwitchSetup,
  showSetupResult,
} from "../providerSetupResult";

import { strict as assert } from "node:assert";
import { test } from "node:test";

const SHIPPED_LINE = "OpenPhysics provider setup action completed.";

/** A configure action's result as the engine answers it. */
function configureResult(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    action_id: "create_mcp_config",
    message: "Updated .mcp.json with the OpenPhysics MCP server configuration; retired 2 artifacts.",
    changed_files: [".mcp.json", ".claude/settings.local.json"],
    metadata: {
      retired: [".codex/skills/openphysics", ".codex/agents/openphysics-calculator.toml"],
      retire_failed: [".opencode/skill/openphysics-scout"],
      unexamined: [".opencode/agent"],
      retire_user_entries: ["mcp.servers.openphysics in .opencode/opencode.json"],
    },
    ...over,
  };
}

/** A result with a message and no list: its report is the head alone. */
function messageOnly(message = "Dismissed 1 finding."): Record<string, unknown> {
  return { action_id: "dismiss_coexistence_findings", message, changed_files: [], metadata: {} };
}

/** Let the notification's answer and the command it runs drain. */
async function drain(): Promise<void> {
  for (let i = 0; i < 10; i += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

// ---- the report ---------------------------------------------------------------

test("a configure result's report: its message, every list under its heading in order, an item a line", () => {
  assert.equal(SETUP_ACTION_COMPLETED_MESSAGE, SHIPPED_LINE);
  const report = setupResultReport(configureResult());
  assert.equal(
    report.message,
    "Updated .mcp.json with the OpenPhysics MCP server configuration; retired 2 artifacts.",
  );
  assert.deepEqual(report.lines, [
    "OpenPhysics provider setup action create_mcp_config: Updated .mcp.json with the OpenPhysics MCP server configuration; retired 2 artifacts.",
    "Files written or removed:",
    "  .mcp.json",
    "  .claude/settings.local.json",
    "Retired:",
    "  .codex/skills/openphysics",
    "  .codex/agents/openphysics-calculator.toml",
    "Could not be removed:",
    "  .opencode/skill/openphysics-scout",
    "Could not be examined:",
    "  .opencode/agent",
    "Left in place as yours:",
    "  mcp.servers.openphysics in .opencode/opencode.json",
  ]);
});

test("a result with a message alone reports its head and no heading", () => {
  const report = setupResultReport(messageOnly());
  assert.equal(report.message, "Dismissed 1 finding.");
  assert.deepEqual(report.lines, [
    "OpenPhysics provider setup action dismiss_coexistence_findings: Dismissed 1 finding.",
  ]);
  assert.equal(report.failed, false);
});

test("an empty, a blank and a numeric message read as the line that ships", () => {
  for (const message of ["", "   \n\t", 42]) {
    const report = setupResultReport({ action_id: "create_mcp_config", message });
    assert.equal(report.message, SHIPPED_LINE, JSON.stringify(message));
    assert.deepEqual(report.lines, [
      `OpenPhysics provider setup action create_mcp_config: ${SHIPPED_LINE}`,
    ]);
  }
});

test("a message with white space around it is trimmed, in the notification and in the head", () => {
  resetVscodeMock();
  const result = { action_id: "create_mcp_config", message: "  Configured.\n" };
  assert.equal(setupResultReport(result).message, "Configured.");
  assert.deepEqual(setupResultReport(result).lines, [
    "OpenPhysics provider setup action create_mcp_config: Configured.",
  ]);
  showSetupResult(result, () => undefined);
  assert.equal(recorded.showInformationMessage[0][0], "Configured.");
});

test("a result that is null, a string or a list reads as the line that ships, with no lines", () => {
  for (const result of [null, "done", [configureResult()]]) {
    assert.deepEqual(
      setupResultReport(result),
      { message: SHIPPED_LINE, lines: [], failed: false },
      JSON.stringify(result),
    );
  }
});

test("a list item that is no string, and an action id that is a number or absent, are written as JSON", () => {
  const report = setupResultReport({
    action_id: 7,
    message: "Configured.",
    changed_files: [{ path: ".mcp.json" }, 3],
  });
  assert.deepEqual(report.lines, [
    "OpenPhysics provider setup action 7: Configured.",
    "Files written or removed:",
    '  {"path":".mcp.json"}',
    "  3",
  ]);
  assert.equal(
    setupResultReport({ message: "Configured." }).lines[0],
    "OpenPhysics provider setup action null: Configured.",
  );
});

test("failed: a retire_failed holding an item, or an event that is a string", () => {
  assert.equal(setupResultReport(configureResult()).failed, true);
  assert.equal(
    setupResultReport({
      action_id: "configure_opencode",
      message: "OpenCode configuration was left untouched: the file is not JSONC.",
      metadata: { event: "opencode_config_refused" },
    }).failed,
    true,
  );
  assert.equal(
    setupResultReport(configureResult({ metadata: { retire_failed: [] } })).failed,
    false,
    "an empty retire_failed says nothing failed",
  );
  assert.equal(
    setupResultReport(configureResult({
      metadata: {
        retired: ["a"],
        retire_failed: [],
        unexamined: ["b"],
        retire_user_entries: ["c"],
      },
    })).failed,
    false,
    "the other three lists are not failures",
  );
});

// ---- which result a manual run shows -----------------------------------------

test("the retry's answer is shown where there is one, the first's otherwise", () => {
  const first = { message: "first" };
  const retry = { message: "retry" };
  assert.equal(setupResultToShow(first, retry), retry);
  assert.equal(setupResultToShow(first, null), null, "a retry that answered null answered");
  assert.equal(setupResultToShow(first, undefined), first);
});

// ---- showing one result -------------------------------------------------------

test("a result's lines go to the channel in order, and its message up with Open details", async () => {
  resetVscodeMock();
  const lines: string[] = [];
  showSetupResult(configureResult({ metadata: {} }), (line) => lines.push(line));
  assert.deepEqual(lines, setupResultReport(configureResult({ metadata: {} })).lines);
  assert.equal(recorded.showWarningMessage.length, 0);
  assert.deepEqual(recorded.showInformationMessage, [[
    "Updated .mcp.json with the OpenPhysics MCP server configuration; retired 2 artifacts.",
    OPEN_DETAILS_ACTION,
  ]]);
  assert.equal(OPEN_DETAILS_ACTION, "Open details");
});

test("a failed result's message is a warning", () => {
  resetVscodeMock();
  showSetupResult(configureResult(), () => undefined);
  assert.equal(recorded.showInformationMessage.length, 0);
  assert.deepEqual(recorded.showWarningMessage, [[
    "Updated .mcp.json with the OpenPhysics MCP server configuration; retired 2 artifacts.",
    OPEN_DETAILS_ACTION,
  ]]);
});

test("Open details shows the output channel, and a failure of that command is handled", async () => {
  resetVscodeMock();
  responses.showInformationMessage.push(OPEN_DETAILS_ACTION);
  showSetupResult(configureResult({ metadata: {} }), () => undefined);
  await drain();
  assert.deepEqual(recorded.executeCommand, [["openphysics.showOutput"]]);

  resetVscodeMock();
  const unhandled: unknown[] = [];
  const onUnhandled = (reason: unknown): void => { unhandled.push(reason); };
  process.on("unhandledRejection", onUnhandled);
  try {
    responses.showInformationMessage.push(OPEN_DETAILS_ACTION);
    responses.executeCommand.push(new Error("no output channel"));
    showSetupResult(configureResult({ metadata: {} }), () => undefined);
    await drain();
    await new Promise((resolve) => setTimeout(resolve, 20));
  } finally {
    process.off("unhandledRejection", onUnhandled);
  }
  assert.deepEqual(recorded.executeCommand, [["openphysics.showOutput"]]);
  assert.deepEqual(unhandled, [], "the command's failure is no unhandled rejection");
});

test("Open details is offered though the caller's appendLine drops the lines", () => {
  resetVscodeMock();
  showSetupResult(configureResult({ metadata: {} }), () => undefined);
  assert.deepEqual(recorded.showInformationMessage[0].slice(1), [OPEN_DETAILS_ACTION]);
});

test("no Open details where the report is its head alone, nor for a result that is no object", () => {
  resetVscodeMock();
  const lines: string[] = [];
  showSetupResult(messageOnly(), (line) => lines.push(line));
  assert.deepEqual(recorded.showInformationMessage, [["Dismissed 1 finding."]]);
  assert.equal(lines.length, 1);

  resetVscodeMock();
  lines.length = 0;
  showSetupResult(null, (line) => lines.push(line));
  assert.deepEqual(recorded.showInformationMessage, [[SHIPPED_LINE]]);
  assert.deepEqual(lines, []);
});

test("showing a result does not wait on the notification's answer", async () => {
  resetVscodeMock();
  // An answer that never comes: the person has not touched the notification.
  responses.showInformationMessage.push(new Promise(() => undefined));
  const call = Promise.resolve(showSetupResult(configureResult({ metadata: {} }), () => undefined));
  const winner = await Promise.race([
    call.then(() => "returned"),
    new Promise((resolve) => setTimeout(() => resolve("timer"), 50)),
  ]);
  assert.equal(winner, "returned");
});

// ---- a provider switch's answer ----------------------------------------------

function switchAnswer(providerSetup: unknown): Record<string, unknown> {
  return { provider: "codex", staff: [], provider_setup: providerSetup };
}

test("a switch's two results are shown in order", () => {
  resetVscodeMock();
  showProviderSwitchSetup(
    switchAnswer({ results: [messageOnly("first"), messageOnly("second")], error: null }),
    () => undefined,
  );
  assert.deepEqual(recorded.showInformationMessage.map((args) => args[0]), ["first", "second"]);
  assert.equal(recorded.showWarningMessage.length, 0);
});

test("a switch's results come first and then its error", () => {
  resetVscodeMock();
  const order: string[] = [];
  const lines: string[] = [];
  const window = vscodeMock.window as unknown as Record<string, (...args: unknown[]) => unknown>;
  const info = window.showInformationMessage;
  const warning = window.showWarningMessage;
  window.showInformationMessage = (...args) => { order.push("information"); return info(...args); };
  window.showWarningMessage = (...args) => { order.push("warning"); return warning(...args); };
  try {
    showProviderSwitchSetup(
      switchAnswer({ results: [configureResult({ metadata: {} })], error: "the second action refused" }),
      (line) => { lines.push(line); },
    );
  } finally {
    window.showInformationMessage = info;
    window.showWarningMessage = warning;
  }
  assert.deepEqual(order, ["information", "warning"]);
  assert.deepEqual(recorded.showInformationMessage.map((args) => args[0]), [
    "Updated .mcp.json with the OpenPhysics MCP server configuration; retired 2 artifacts.",
  ]);
  assert.deepEqual(recorded.showWarningMessage, [[
    "The provider changed, but its setup did not complete: the second action refused",
    OPEN_DETAILS_ACTION,
  ]]);
  assert.equal(
    lines.at(-1),
    "OpenPhysics provider switch: the setup did not complete: the second action refused",
  );
  assert.deepEqual(lines.slice(0, -1), setupResultReport(configureResult({ metadata: {} })).lines);
});

test("a switch's error with no result: a warning naming it, a line, and no action", () => {
  resetVscodeMock();
  const lines: string[] = [];
  showProviderSwitchSetup(switchAnswer({ results: [], error: ".mcp.json is not JSON." }), (line) => lines.push(line));
  assert.deepEqual(recorded.showWarningMessage, [[
    "The provider changed, but its setup did not complete: .mcp.json is not JSON.",
  ]]);
  assert.deepEqual(lines, ["OpenPhysics provider switch: the setup did not complete: .mcp.json is not JSON."]);
  assert.equal(recorded.showInformationMessage.length, 0);
});

test("a switch's error carries Open details after a result that listed files, and not after a head alone", () => {
  resetVscodeMock();
  showProviderSwitchSetup(
    switchAnswer({ results: [configureResult({ metadata: {} })], error: "refused" }),
    () => undefined,
  );
  assert.deepEqual(recorded.showWarningMessage.at(-1)!.slice(1), [OPEN_DETAILS_ACTION]);

  resetVscodeMock();
  showProviderSwitchSetup(switchAnswer({ results: [messageOnly()], error: "refused" }), () => undefined);
  assert.deepEqual(recorded.showWarningMessage, [[
    "The provider changed, but its setup did not complete: refused",
  ]]);
});

test("a switch's results that are no list leave its error shown; an element that is no object is skipped", () => {
  resetVscodeMock();
  showProviderSwitchSetup(switchAnswer({ results: "nothing", error: "refused" }), () => undefined);
  assert.equal(recorded.showInformationMessage.length, 0);
  assert.deepEqual(recorded.showWarningMessage.map((args) => args[0]), [
    "The provider changed, but its setup did not complete: refused",
  ]);

  resetVscodeMock();
  showProviderSwitchSetup(
    switchAnswer({ results: [null, "done", [1], messageOnly("kept")], error: null }),
    () => undefined,
  );
  assert.deepEqual(recorded.showInformationMessage.map((args) => args[0]), ["kept"]);
});

test("an answer of any other shape shows nothing and throws nothing", () => {
  for (const answer of [
    undefined,
    null,
    { provider: "codex" },
    switchAnswer("set up"),
    switchAnswer({ results: "nothing" }),
  ]) {
    resetVscodeMock();
    const lines: string[] = [];
    assert.doesNotThrow(() => showProviderSwitchSetup(answer, (line) => lines.push(line)));
    assert.equal(recorded.showInformationMessage.length, 0, JSON.stringify(answer));
    assert.equal(recorded.showWarningMessage.length, 0, JSON.stringify(answer));
    assert.deepEqual(lines, []);
  }
});

// ---- engine text in a notification -------------------------------------------

const LINK = "[x](command:workbench.action.reloadWindow)";
const BROKEN = "[x]​(command:workbench.action.reloadWindow)";

test("a text with no ] before a ( reaches a notification unchanged", () => {
  assert.equal(notificationText("Retired .codex/skills/openphysics (file stem)."), "Retired .codex/skills/openphysics (file stem).");
  assert.equal(notificationText("a ] then ( later"), "a ] then ( later");
  assert.equal(notificationText(`${LINK} and ${LINK}`), `${BROKEN} and ${BROKEN}`);
});

test("a result's message reaches the notification with its link broken and the channel whole", () => {
  resetVscodeMock();
  const lines: string[] = [];
  const message = `Retired 1 OpenPhysics artifact(s): .opencode/agent/openphysics-${LINK}.md`;
  showSetupResult(
    { action_id: "configure_opencode", message, changed_files: [`.opencode/agent/openphysics-${LINK}.md`] },
    (line) => lines.push(line),
  );
  assert.deepEqual(recorded.showInformationMessage, [[
    `Retired 1 OpenPhysics artifact(s): .opencode/agent/openphysics-${BROKEN}.md`,
    OPEN_DETAILS_ACTION,
  ]]);
  assert.deepEqual(lines, [
    `OpenPhysics provider setup action configure_opencode: ${message}`,
    "Files written or removed:",
    `  .opencode/agent/openphysics-${LINK}.md`,
  ]);
});

test("a failed result's warning reaches the notification with its link broken and the channel whole", () => {
  resetVscodeMock();
  const lines: string[] = [];
  const message = `Could not remove 1 OpenPhysics artifact(s): .opencode/agent/openphysics-${LINK}.md`;
  showSetupResult(
    {
      action_id: "configure_opencode",
      message,
      metadata: { retire_failed: [`.opencode/agent/openphysics-${LINK}.md`] },
    },
    (line) => lines.push(line),
  );
  assert.equal(recorded.showInformationMessage.length, 0);
  assert.deepEqual(recorded.showWarningMessage, [[
    `Could not remove 1 OpenPhysics artifact(s): .opencode/agent/openphysics-${BROKEN}.md`,
    OPEN_DETAILS_ACTION,
  ]]);
  assert.deepEqual(lines, [
    `OpenPhysics provider setup action configure_opencode: ${message}`,
    "Could not be removed:",
    `  .opencode/agent/openphysics-${LINK}.md`,
  ]);
});

test("a switch's warning reaches the notification with its link broken and the channel whole", () => {
  resetVscodeMock();
  const lines: string[] = [];
  showProviderSwitchSetup(switchAnswer({ results: [], error: `refused ${LINK}` }), (line) => lines.push(line));
  assert.deepEqual(recorded.showWarningMessage, [[
    `The provider changed, but its setup did not complete: refused ${BROKEN}`,
  ]]);
  assert.deepEqual(lines, [`OpenPhysics provider switch: the setup did not complete: refused ${LINK}`]);
});

// ---- what no other test held -------------------------------------------------

test("a notification dismissed, or answered with anything but Open details, runs no command", async () => {
  for (const answer of [undefined, "Dismiss", "open details"]) {
    resetVscodeMock();
    responses.showInformationMessage.push(answer);
    showSetupResult(configureResult({ metadata: {} }), () => undefined);
    await drain();
    assert.deepEqual(recorded.executeCommand, [], String(answer));
  }
});

test("failed only where the event is a string", () => {
  for (const event of [true, 1, { cause: "refused" }, ["refused"]]) {
    assert.equal(
      setupResultReport({ message: "Configured.", metadata: { event } }).failed,
      false,
      JSON.stringify(event),
    );
  }
  assert.equal(setupResultReport({ message: "Configured.", metadata: { event: "" } }).failed, true);
});

test("a switch's error is shown trimmed, and one of white space alone is not shown", () => {
  resetVscodeMock();
  const lines: string[] = [];
  showProviderSwitchSetup(switchAnswer({ results: [], error: "  refused\n" }), (line) => lines.push(line));
  assert.deepEqual(recorded.showWarningMessage, [["The provider changed, but its setup did not complete: refused"]]);
  assert.deepEqual(lines, ["OpenPhysics provider switch: the setup did not complete: refused"]);

  resetVscodeMock();
  lines.length = 0;
  showProviderSwitchSetup(switchAnswer({ results: [], error: " \n\t" }), (line) => lines.push(line));
  assert.equal(recorded.showWarningMessage.length, 0);
  assert.deepEqual(lines, []);
});

// ---- the question asked before an action runs --------------------------------------

const DESCRIBED = {
  label: "Configure MCP",
  requires_confirmation: true,
  description: "Removes the OpenPhysics files of other harnesses. Then registers the server.",
};

test("the question names the action and carries the engine's description as the dialog's detail", async () => {
  resetVscodeMock();
  responses.showWarningMessage.push("Run");
  assert.equal(await confirmSetupAction(DESCRIBED), true);
  assert.deepEqual(recorded.showWarningMessage, [
    ["Run “Configure MCP”?", { modal: true, detail: DESCRIBED.description }, "Run"],
  ]);
});

test("a question dismissed answers that the action may not run", async () => {
  resetVscodeMock();
  assert.equal(await confirmSetupAction(DESCRIBED), false);
  assert.equal(recorded.showWarningMessage.length, 1);
});

test("an action the engine serves no description for is asked about with no detail", async () => {
  resetVscodeMock();
  for (const description of [undefined, null, "  "]) {
    responses.showWarningMessage.push("Run");
    assert.equal(await confirmSetupAction({ label: "Fix MCP Routing", requires_confirmation: true, description }), true);
  }
  assert.deepEqual(recorded.showWarningMessage, [
    ["Run “Fix MCP Routing”?", { modal: true }, "Run"],
    ["Run “Fix MCP Routing”?", { modal: true }, "Run"],
    ["Run “Fix MCP Routing”?", { modal: true }, "Run"],
  ]);
});

test("an action that says it needs no confirmation runs with no question", async () => {
  resetVscodeMock();
  assert.equal(await confirmSetupAction({ ...DESCRIBED, requires_confirmation: false }), true);
  assert.deepEqual(recorded.showWarningMessage, []);
});
