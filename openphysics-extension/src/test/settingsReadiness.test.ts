// The DOM harness installs the vscode double; import it before anything
// editor-coupled.
import { deps, hostResult, openSettingsDom, proposalFrame, SettingsDom } from "./settingsPanelDom";
import { recorded, responses } from "./vscodeMock";
import { readinessFocus } from "../panels/settingsPanel";
import { mathNodes } from "./katexStub";

import assert from "node:assert/strict";
import test from "node:test";

/**
 * The Settings panel's Readiness group: what the page draws from the host
 * state's readiness envelope, its action buttons and their lock, and the focus
 * an open puts on it. The page alone runs on the DOM harness; the names the
 * panel and its page share run with the panel's own posts dispatched into the
 * mounted page.
 */

const resolved = {
  effective: { provider: "codex", capabilities: {} },
  layers: {},
  provenance: {},
};

const FIX = { id: "codex.fix_mcp_routing", label: "Fix MCP Routing", provider: "codex", requires_confirmation: true };

function check(id: string, status: string, extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id,
    label: `Label ${id}`,
    status,
    severity: "info",
    message: `Message ${id}`,
    setup_action_id: null,
    remedy: null,
    ...extra,
  };
}

/** Statuses mixed, and within one status not in alphabetical order. */
const CHECKS = [
  check("skills", "warning"),
  check("mcp_routing", "blocking", { remedy: "Run the routing fix.", setup_action_id: FIX.id }),
  check("project", "ready", { remedy: "" }),
  check("zeta", "unknown"),
  check("alpha", "warning"),
  check("odd", "surprising"),
  check("mcp_transport", "blocking", { setup_action_id: FIX.id }),
  check("ghost", "warning", { setup_action_id: "codex.not_offered" }),
];

const ENVELOPE = {
  project_root: "/project",
  provider: "codex",
  overall_status: "blocking",
  checks: CHECKS,
  setup_actions: [FIX],
};

function current(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return hostResult({ readinessChecks: CHECKS, setupActions: [FIX], ...overrides });
}

const STALE = { type: "host-loading", hostCurrent: false, hostLoading: false, hostStale: true };
const LOADING_KEPT = { type: "host-loading", hostCurrent: false, hostLoading: true, hostStale: true };
const ERROR_KEPT = { type: "host-error", hostCurrent: false, hostLoading: false, hostStale: true, message: "probe timed out" };

async function readinessPage(
  frame: Record<string, unknown> = current(),
  options: { smartField?: "stub" | "real" } = {},
): Promise<SettingsDom> {
  const view = await openSettingsDom({
    resolved,
    hostFrame: frame,
    dependencies: deps({ readiness: ENVELOPE as never }),
    smartField: options.smartField,
  });
  view.click('[data-group="readiness"]');
  return view;
}

/** The group's rows as a sequence: a heading as `#<text>`, a check as its id. */
function layout(view: SettingsDom): string[] {
  return [...view.rows().querySelectorAll(".readiness-heading, [data-check]")].map((el) =>
    el.classList.contains("readiness-heading") ? `#${el.textContent}` : el.getAttribute("data-check")!,
  );
}

function actionButtons(view: SettingsDom): HTMLButtonElement[] {
  return [...view.rows().querySelectorAll("[data-setup-action]")] as HTMLButtonElement[];
}

function hostSentence(view: SettingsDom): string {
  return view.rows().querySelector(".host-state")?.textContent ?? "";
}

/** Record each scroll by the check id of the row it was asked of. */
function stubScroll(view: SettingsDom): string[] {
  const calls: string[] = [];
  const proto = (view.dom.window as unknown as { HTMLElement: { prototype: Record<string, unknown> } })
    .HTMLElement.prototype;
  proto.scrollIntoView = function (this: Element) {
    calls.push(this.getAttribute("data-check") ?? "?");
  };
  return calls;
}

function typeSearch(view: SettingsDom, text: string): void {
  const input = view.need<HTMLInputElement>("#search");
  input.value = text;
  input.dispatchEvent(new view.dom.window.Event("input"));
}

test("the rail holds Readiness before Diagnostics, with its title and help", async () => {
  const view = await readinessPage();
  const rail = [...view.dom.window.document.querySelectorAll("#rail [data-group]")].map((b) =>
    b.getAttribute("data-group"),
  );
  assert.equal(rail.indexOf("readiness") + 1, rail.indexOf("diagnostics"));
  assert.equal(view.need("#group-title").textContent, "Readiness");
  assert.equal(
    view.need("#group-help").textContent,
    "Every check on this project's setup, its provider and its capabilities, the most severe first.",
  );
  view.close();
});

test("the checks stand under their status, most severe first, each in the envelope's order", async () => {
  const view = await readinessPage();
  assert.deepEqual(layout(view), [
    "#Blocking", "mcp_routing", "mcp_transport",
    // A status outside the vocabulary stands under Unknown.
    "#Unknown", "zeta", "odd",
    "#Warning", "skills", "alpha", "ghost",
    "#Ready", "project",
  ]);
  view.close();
});

test("a status with no check has no heading", async () => {
  const view = await readinessPage(current({
    readinessChecks: [check("b", "warning"), check("a", "blocking")],
  }));
  assert.deepEqual(layout(view), ["#Blocking", "a", "#Warning", "b"]);
  view.close();
});

test("a row gives its label, its message and its remedy, the remedy a paragraph with no lead-in", async () => {
  const view = await readinessPage();
  const row = view.need('[data-check="mcp_routing"]');
  assert.equal(row.querySelector(".readiness-label")!.textContent, "Label mcp_routing");
  assert.equal(row.querySelector(".readiness-message")!.textContent, "Message mcp_routing");
  const remedy = row.querySelector(".readiness-remedy")!;
  assert.equal(remedy.tagName, "P");
  assert.equal(remedy.textContent, "Run the routing fix.");
  // A remedy that is null, or an empty string, is no remedy.
  assert.equal(view.need('[data-check="skills"]').querySelector(".readiness-remedy"), null);
  assert.equal(view.need('[data-check="project"]').querySelector(".readiness-remedy"), null);
  view.close();
});

test("served markup and TeX show as text, typeset nowhere", async () => {
  const action = { ...FIX, label: "<b>Fix</b> $d$" };
  const view = await readinessPage(
    current({
      readinessChecks: [
        check("tex", "blocking", {
          label: "<b>bold</b> $a^2$",
          message: "<i>it</i> $\\beta$",
          remedy: "<em>em</em> $c$",
          setup_action_id: FIX.id,
        }),
      ],
      setupActions: [action],
    }),
    { smartField: "real" },
  );
  const row = view.need('[data-check="tex"]');
  assert.deepEqual(mathNodes(view.rows()), []);
  assert.equal(row.querySelector("b, i, em"), null);
  assert.equal(row.querySelector(".readiness-label")!.textContent, "<b>bold</b> $a^2$");
  assert.equal(row.querySelector(".readiness-message")!.textContent, "<i>it</i> $\\beta$");
  assert.equal(row.querySelector(".readiness-remedy")!.textContent, "<em>em</em> $c$");
  assert.equal(row.querySelector("[data-setup-action]")!.textContent, "<b>Fix</b> $d$");
  view.close();
});

test("a check naming an offered action carries its button, and one naming another none", async () => {
  const view = await readinessPage();
  for (const id of ["mcp_routing", "mcp_transport"]) {
    const buttons = [...view.need(`[data-check="${id}"]`).querySelectorAll("[data-setup-action]")];
    assert.equal(buttons.length, 1, id);
    assert.equal(buttons[0].getAttribute("data-setup-action"), FIX.id);
    assert.equal(buttons[0].textContent, "Fix MCP Routing");
  }
  assert.equal(view.need('[data-check="ghost"]').querySelector("[data-setup-action]"), null);
  assert.equal(actionButtons(view).length, 2);
  view.close();
});

test("the button is live on a current state, and disabled on a stale, a loading and an errored one", async () => {
  const view = await readinessPage();
  assert.ok(actionButtons(view).every((button) => !button.disabled));
  for (const frame of [STALE, LOADING_KEPT, ERROR_KEPT]) {
    view.dispatch({ ...frame, readinessChecks: CHECKS, setupActions: [FIX] });
    assert.equal(actionButtons(view).length, 2, String(frame.type));
    assert.ok(actionButtons(view).every((button) => button.disabled), JSON.stringify(frame));
    view.dispatch(current());
    assert.ok(actionButtons(view).every((button) => !button.disabled));
  }
  view.close();
});

test("a click posts its action and holds the buttons until the run ends or the host disconnects", async () => {
  const view = await readinessPage();
  view.click(`[data-check="mcp_transport"] [data-setup-action]`);
  assert.deepEqual(view.postedOf("readiness-run-action"), [
    { type: "readiness-run-action", actionId: FIX.id },
  ]);
  assert.ok(actionButtons(view).every((button) => button.disabled));

  // A redraw keeps them held.
  view.dispatch(current());
  assert.ok(actionButtons(view).every((button) => button.disabled));

  view.dispatch({ type: "readiness-action-ended" });
  assert.ok(actionButtons(view).every((button) => !button.disabled));

  view.click(`[data-check="mcp_routing"] [data-setup-action]`);
  assert.ok(actionButtons(view).every((button) => button.disabled));
  view.dispatch({ type: "host-disconnected" });
  view.dispatch(current());
  assert.equal(actionButtons(view).length, 2);
  assert.ok(actionButtons(view).every((button) => !button.disabled));
  view.close();
});

test("where no host result stands, the host's sentence stands alone", async () => {
  const states: Array<[string, Record<string, unknown>]> = [
    ["loading, nothing kept", { type: "host-loading", hostCurrent: false, hostLoading: true, hostStale: false, readinessChecks: [], setupActions: [] }],
    ["an error, nothing kept", { type: "host-error", hostCurrent: false, hostLoading: false, hostStale: false, message: "project not initialized", readinessChecks: [], setupActions: [] }],
    ["a disconnect", { type: "host-disconnected" }],
    ["a change of connection", { type: "host-loading", hostCurrent: false, hostLoading: false, hostStale: false, readinessChecks: [], setupActions: [] }],
  ];
  for (const [name, frame] of states) {
    const view = await readinessPage();
    assert.equal(layout(view).length, 12, name);
    view.dispatch(frame);
    assert.notEqual(hostSentence(view), "", name);
    assert.deepEqual(layout(view), [], name);
    // The sentence is all the group prints.
    assert.equal(view.rows().children.length, 1, name);
    view.close();
  }
});

test("a current state prints no host sentence above the list", async () => {
  const view = await readinessPage();
  assert.equal(view.rows().querySelector(".host-state"), null);
  view.dispatch(STALE);
  assert.match(hostSentence(view), /Host availability is stale/);
  assert.equal(view.rows().firstElementChild!.classList.contains("host-state"), true);
  view.close();
});

test("before any host message the group says a first load's sentence, while Capabilities says a disconnect's", async () => {
  const view = await openSettingsDom({ resolved, frames: "none" });
  view.dispatch({ type: "settings-fast", resolved, mustBeMain: [] });
  view.click('[data-group="readiness"]');
  assert.equal(hostSentence(view), "Checking host availability.");
  assert.deepEqual(layout(view), []);
  view.click('[data-group="capabilities"]');
  assert.match(hostSentence(view), /engine is disconnected/);
  view.close();
});

test("the group is drawn before the settings read has come", async () => {
  const view = await openSettingsDom({ resolved, frames: "none" });
  view.dispatch(current());
  view.click('[data-group="readiness"]');
  assert.equal(layout(view).length, 12);
  assert.doesNotMatch(view.rows().textContent!, /Loading/);
  view.close();
});

test("an envelope with no setup_actions key is drawn with no button", async () => {
  const view = await readinessPage();
  view.panel.publishHostState({
    connectionGeneration: "generation-1",
    applicability: { initializedResearchProject: true, authoringMode: false },
    epoch: 2,
    loading: false,
    current: true,
    stale: false,
    disconnected: false,
    readiness: { project_root: "/project", provider: "codex", overall_status: "blocking", checks: CHECKS } as never,
  });
  view.dispatch(recorded.posted.at(-1) as Record<string, unknown>);
  assert.equal(layout(view).length, 12);
  assert.equal(actionButtons(view).length, 0);
  view.close();
});

test("the list is kept through a stale state and emptied by a disconnect", async () => {
  const view = await readinessPage();
  view.dispatch(STALE);
  assert.equal(layout(view).length, 12);
  view.dispatch(current());
  view.dispatch({ type: "host-disconnected" });
  assert.deepEqual(layout(view), []);
  // A later frame that carries no list finds none kept.
  view.dispatch(hostResult());
  assert.deepEqual(layout(view), []);
  view.close();
});

test("the group's Re-scan button is the Capabilities group's and posts rescan", async () => {
  const view = await readinessPage();
  const readinessButton = view.need("#rescan").outerHTML;
  view.click("#rescan");
  assert.equal(view.postedOf("rescan").length, 1);
  view.click('[data-group="capabilities"]');
  assert.equal(view.need("#rescan").outerHTML, readinessButton);
  view.close();
});

// ---- the focus ---------------------------------------------------------------

test("a focus on a check selects the group, clears a search and scrolls to its row once", async () => {
  const view = await readinessPage();
  const scrolls = stubScroll(view);
  view.click('[data-group="workflow"]');
  typeSearch(view, "max");
  assert.equal(view.need("#group-title").textContent, "Search");

  view.dispatch({ type: "focus-readiness", checkId: "alpha" });
  assert.equal(view.need("#group-title").textContent, "Readiness");
  assert.equal(view.need<HTMLInputElement>("#search").value, "");
  assert.deepEqual(scrolls, ["alpha"]);

  // What an open sends after its focus redraws the group and scrolls nowhere.
  view.dispatch({ type: "settings-fast", resolved, mustBeMain: [] });
  view.dispatch(current());
  view.dispatch(current());
  assert.deepEqual(scrolls, ["alpha"]);
  view.close();
});

test("a readiness focus blurs an ordinary row input before drawing the group", async () => {
  const view = await readinessPage();
  view.click('[data-group="workflow"]');
  const editor = view.need<HTMLInputElement>('[data-field="workflow.max_rounds"]');
  let blurred = false;
  editor.addEventListener("blur", () => { blurred = true; });
  editor.focus();
  assert.equal(view.dom.window.document.activeElement, editor);

  view.dispatch({ type: "focus-readiness", checkId: "alpha" });
  assert.equal(blurred, true);
  assert.equal(view.need("#group-title").textContent, "Readiness");
  assert.equal(layout(view).length, 12);
  view.close();
});

test("a focus that comes before the envelope is spent when the envelope comes", async () => {
  const view = await openSettingsDom({
    resolved,
    hostFrame: { type: "host-loading", hostCurrent: false, hostLoading: true, hostStale: false },
  });
  const scrolls = stubScroll(view);
  view.dispatch({ type: "focus-readiness", checkId: "alpha" });
  assert.deepEqual(scrolls, []);
  view.dispatch(current());
  assert.deepEqual(scrolls, ["alpha"]);
  view.close();
});

test("a focus spent on a list without its check does nothing when the check appears later", async () => {
  const view = await readinessPage();
  const scrolls = stubScroll(view);
  view.dispatch({ type: "focus-readiness", checkId: "newer" });
  assert.deepEqual(scrolls, []);
  view.dispatch(current({ readinessChecks: [...CHECKS, check("newer", "blocking")] }));
  assert.deepEqual(scrolls, []);
  view.close();
});

test("a pending check is dropped by a click in the rail and by a search", async () => {
  const loading = { type: "host-loading", hostCurrent: false, hostLoading: true, hostStale: false };

  const railed = await openSettingsDom({ resolved, hostFrame: loading });
  const railScrolls = stubScroll(railed);
  railed.dispatch({ type: "focus-readiness", checkId: "alpha" });
  railed.click('[data-group="diagnostics"]');
  railed.click('[data-group="readiness"]');
  railed.dispatch(current());
  assert.equal(layout(railed).length, 12);
  assert.deepEqual(railScrolls, []);
  railed.close();

  const searched = await openSettingsDom({ resolved, hostFrame: loading });
  const searchScrolls = stubScroll(searched);
  searched.dispatch({ type: "focus-readiness", checkId: "alpha" });
  typeSearch(searched, "log");
  typeSearch(searched, "");
  searched.dispatch(current());
  assert.equal(layout(searched).length, 12);
  assert.deepEqual(searchScrolls, []);
  searched.close();
});

test("a focus naming no check selects the group and scrolls to nothing", async () => {
  const view = await readinessPage();
  const scrolls = stubScroll(view);
  view.click('[data-group="workflow"]');
  view.dispatch({ type: "focus-readiness" });
  assert.equal(view.need("#group-title").textContent, "Readiness");
  view.dispatch(current());
  assert.deepEqual(scrolls, []);
  view.close();
});

test("where the page has no scroll, a focused draw still completes", async () => {
  const view = await readinessPage();
  assert.equal(
    typeof (view.dom.window as unknown as { HTMLElement: { prototype: Record<string, unknown> } })
      .HTMLElement.prototype.scrollIntoView,
    "undefined",
  );
  view.dispatch({ type: "focus-readiness", checkId: "mcp_routing" });
  view.click('[data-check="mcp_routing"] [data-setup-action]');
  assert.deepEqual(view.postedOf("readiness-run-action"), [
    { type: "readiness-run-action", actionId: FIX.id },
  ]);
  view.close();
});

test("readinessFocus names the group, and the check where one is given", () => {
  assert.deepEqual(readinessFocus("mcp_routing"), { group: "readiness", checkId: "mcp_routing" });
  assert.deepEqual(readinessFocus(), { group: "readiness" });
});

// ---- the names the panel and its page share ---------------------------------

function panelPosts(type: string, from = 0): Array<Record<string, unknown>> {
  return (recorded.posted.slice(from) as Array<Record<string, unknown>>).filter((m) => m.type === type);
}

test("the panel's host state, as it posts it, draws the page's list", async () => {
  const view = await openSettingsDom({ resolved, frames: "none" });
  view.dispatch({ type: "settings-fast", resolved, mustBeMain: [] });
  view.panel.publishHostState({
    connectionGeneration: "generation-1",
    applicability: { initializedResearchProject: true, authoringMode: false },
    epoch: 2,
    loading: false,
    current: true,
    stale: false,
    disconnected: false,
    readiness: ENVELOPE as never,
  });
  view.dispatch(panelPosts("host-result").at(-1)!);
  view.click('[data-group="readiness"]');
  assert.equal(layout(view).length, 12);
  assert.equal(actionButtons(view).length, 2);
  view.close();
});

test("the panel's focus, as it posts it, selects the group and scrolls to its check", async () => {
  const view = await openSettingsDom({
    resolved,
    dependencies: deps({ readiness: ENVELOPE as never }),
    hostFrame: { type: "host-loading", hostCurrent: false, hostLoading: true, hostStale: false },
  });
  const scrolls = stubScroll(view);
  view.click('[data-group="workflow"]');
  const from = recorded.posted.length;
  await view.panel.open(readinessFocus("alpha"));
  for (const message of recorded.posted.slice(from) as Array<Record<string, unknown>>) {
    view.dispatch(message);
  }
  assert.equal(view.need("#group-title").textContent, "Readiness");
  assert.deepEqual(scrolls, ["alpha"]);
  view.close();
});

test("the page's run message, as it posts it, runs the action, and the panel's end frees the page", async () => {
  const view = await readinessPage(current());
  const webview = recorded.webviewPanels.at(-1)!;
  view.click('[data-check="mcp_routing"] [data-setup-action]');
  const [run] = view.postedOf("readiness-run-action");
  const from = recorded.posted.length;
  responses.showWarningMessage.push("Run");
  await webview.__receive(run);
  assert.deepEqual(
    recorded.executeCommand.filter(([command]) => command === "openphysics.runProviderSetupAction"),
    [["openphysics.runProviderSetupAction", FIX.id]],
  );
  const [ended] = panelPosts("readiness-action-ended", from);
  assert.ok(ended);
  assert.ok(actionButtons(view).every((button) => button.disabled));
  view.dispatch(ended);
  assert.ok(actionButtons(view).every((button) => !button.disabled));
  view.close();
});

// ---- served ids, several actions, the sentence in each kept state -----------

test("ids holding a quote, a bracket, an ampersand and markup stand raw in their attributes", async () => {
  const checkId = `x"><img src=x id=pwn>&'q]`;
  const actionId = `a"><img id=pwn2>&'b]`;
  const action = { ...FIX, id: actionId, label: "Fix it" };
  const view = await readinessPage(current({
    readinessChecks: [check(checkId, "blocking", { setup_action_id: actionId })],
    setupActions: [action],
  }));
  const scrolls = stubScroll(view);
  assert.equal(view.rows().querySelector("img"), null);
  const rows = [...view.rows().querySelectorAll("[data-check]")];
  assert.deepEqual(rows.map((row) => row.getAttribute("data-check")), [checkId]);
  const buttons = actionButtons(view);
  assert.deepEqual(buttons.map((button) => button.getAttribute("data-setup-action")), [actionId]);

  buttons[0].click();
  assert.deepEqual(view.postedOf("readiness-run-action"), [{ type: "readiness-run-action", actionId }]);

  view.dispatch({ type: "readiness-action-ended" });
  view.dispatch({ type: "focus-readiness", checkId });
  assert.deepEqual(scrolls, [checkId]);
  view.close();
});

test("two checks naming two offered actions each carry their own action's button", async () => {
  const dismiss = { id: "opencode.dismiss", label: "Dismiss the warnings", provider: "opencode", requires_confirmation: true };
  const view = await readinessPage(current({
    readinessChecks: [
      check("first", "blocking", { setup_action_id: FIX.id }),
      check("second", "blocking", { setup_action_id: dismiss.id }),
    ],
    setupActions: [FIX, dismiss],
  }));
  for (const [id, action] of [["first", FIX], ["second", dismiss]] as const) {
    const button = view.need(`[data-check="${id}"] [data-setup-action]`);
    assert.equal(button.getAttribute("data-setup-action"), action.id, id);
    assert.equal(button.textContent, action.label, id);
  }
  view.click('[data-check="second"] [data-setup-action]');
  assert.deepEqual(view.postedOf("readiness-run-action"), [
    { type: "readiness-run-action", actionId: dismiss.id },
  ]);
  view.close();
});

test("a loading and an errored state with a result kept say so above the list", async () => {
  const view = await readinessPage();
  view.dispatch({ ...LOADING_KEPT, readinessChecks: CHECKS, setupActions: [FIX] });
  assert.equal(hostSentence(view), "Refreshing host availability. Retained results are display-only.");
  assert.equal(layout(view).length, 12);
  view.dispatch({ ...ERROR_KEPT, readinessChecks: CHECKS, setupActions: [FIX] });
  assert.equal(
    hostSentence(view),
    "Host availability could not be refreshed: probe timed out Retained results are display-only.",
  );
  assert.equal(layout(view).length, 12);
  view.close();
});

test("a message and a remedy keep their line breaks and wrap anywhere", async () => {
  const view = await readinessPage();
  const styles = [...view.dom.window.document.querySelectorAll("style")].map((el) => el.textContent).join("\n");
  const rule = /\.readiness-text\s*\{([^}]*)\}/.exec(styles);
  assert.ok(rule, "the page styles its served texts");
  assert.match(rule[1], /white-space:\s*pre-wrap;/);
  assert.match(rule[1], /overflow-wrap:\s*anywhere;/);
  assert.ok(view.need('[data-check="mcp_routing"] .readiness-message').classList.contains("readiness-text"));
  assert.ok(view.need('[data-check="mcp_routing"] .readiness-remedy').classList.contains("readiness-text"));
  view.close();
});

test("a page whose first host message is a disconnect says the disconnect", async () => {
  const view = await openSettingsDom({ resolved, frames: "none" });
  view.dispatch({ type: "settings-fast", resolved, mustBeMain: [] });
  view.dispatch({ type: "host-disconnected" });
  view.click('[data-group="readiness"]');
  assert.match(hostSentence(view), /engine is disconnected/);
  assert.deepEqual(layout(view), []);
  view.close();
});

test("a malformed envelope draws what it can and throws nothing", async () => {
  const view = await readinessPage(current({ readinessChecks: [], setupActions: [] }));
  const errors: unknown[] = [];
  view.dom.window.addEventListener("error", (event) => errors.push((event as ErrorEvent).message));
  view.dispatch(current({
    readinessChecks: [null, [], check("c1", "constructor"), check("a", "blocking", { setup_action_id: FIX.id })],
    setupActions: [null, FIX],
  }));
  assert.deepEqual(errors, []);
  assert.deepEqual(layout(view), ["#Blocking", "a", "#Unknown", "c1"]);
  assert.equal(view.need('[data-check="a"] [data-setup-action]').getAttribute("data-setup-action"), FIX.id);
  view.close();
});

// ---- the focus, after the reviews ----------------------------------------------

test("a later focus naming no check clears an earlier pending one", async () => {
  const view = await openSettingsDom({
    resolved,
    hostFrame: { type: "host-loading", hostCurrent: false, hostLoading: true, hostStale: false },
  });
  const scrolls = stubScroll(view);
  view.dispatch({ type: "focus-readiness", checkId: "alpha" });
  view.dispatch({ type: "focus-readiness" });
  view.dispatch(current());
  assert.deepEqual(scrolls, []);
  view.close();
});

test("a stale list keeps the check pending, and the current list that holds it takes the scroll and the focus", async () => {
  const view = await readinessPage();
  const scrolls = stubScroll(view);
  view.dispatch({ ...STALE, readinessChecks: CHECKS, setupActions: [FIX] });
  view.dispatch({ type: "focus-readiness", checkId: "newer" });
  assert.equal(layout(view).length, 12, "the stale list is drawn");
  assert.deepEqual(scrolls, []);

  view.dispatch(current({ readinessChecks: [...CHECKS, check("newer", "blocking")] }));
  assert.deepEqual(scrolls, ["newer"]);
  assert.equal(view.dom.window.document.activeElement, view.need('[data-check="newer"]'));
  view.dispatch(current({ readinessChecks: [...CHECKS, check("newer", "blocking")] }));
  assert.deepEqual(scrolls, ["newer"]);
  view.close();
});

// ---- the list for a keyboard and a screen reader --------------------------------

test("headings are headings, each status's checks a list, each button described by its check's label", async () => {
  const view = await readinessPage();
  const headings = [...view.rows().querySelectorAll(".readiness-heading")];
  assert.equal(headings.length, 4);
  for (const heading of headings) {
    assert.equal(heading.getAttribute("role"), "heading");
    assert.equal(heading.getAttribute("aria-level"), "3");
    const list = heading.nextElementSibling!;
    assert.equal(list.getAttribute("role"), "list");
    assert.ok(list.children.length > 0);
    for (const item of [...list.children]) {
      assert.equal(item.getAttribute("role"), "listitem");
      assert.equal(item.getAttribute("tabindex"), "-1");
    }
  }
  for (const button of actionButtons(view)) {
    const described = button.getAttribute("aria-describedby")!;
    const label = view.dom.window.document.getElementById(described)!;
    assert.ok(label, described);
    assert.equal(label, button.closest("[data-check]")!.querySelector(".readiness-label"));
    assert.doesNotMatch(described, /mcp_/);
  }
  view.close();
});

test("an identical host message writes nothing, and the focused button keeps the focus and its click", async () => {
  const view = await readinessPage();
  const button = view.need<HTMLButtonElement>('[data-check="mcp_transport"] [data-setup-action]');
  button.focus();
  view.dispatch(current());
  assert.equal(view.need('[data-check="mcp_transport"] [data-setup-action]'), button);
  assert.equal(view.dom.window.document.activeElement, button);
  button.click();
  assert.deepEqual(view.postedOf("readiness-run-action"), [{ type: "readiness-run-action", actionId: FIX.id }]);
  view.close();
});

test("a changed list keeps the focus on the same check's button, and a click leaves it on the row", async () => {
  const view = await readinessPage();
  view.need<HTMLButtonElement>('[data-check="mcp_transport"] [data-setup-action]').focus();
  view.dispatch(current({ readinessChecks: [check("added", "warning"), ...CHECKS] }));
  const active = view.dom.window.document.activeElement!;
  assert.equal(active.getAttribute("data-setup-action"), FIX.id);
  assert.equal(active.closest("[data-check]")!.getAttribute("data-check"), "mcp_transport");

  (active as HTMLButtonElement).click();
  assert.equal(view.dom.window.document.activeElement, view.need('[data-check="mcp_transport"]'));
  view.close();
});

test("the panel's click on an offered action runs it past a null among the actions", async () => {
  const view = await openSettingsDom({
    resolved,
    dependencies: deps({ readiness: { ...ENVELOPE, setup_actions: [null, FIX] } as never }),
    hostFrame: current({ setupActions: [null, FIX] }),
  });
  view.click('[data-group="readiness"]');
  const webview = recorded.webviewPanels.at(-1)!;
  view.click('[data-check="mcp_routing"] [data-setup-action]');
  const from = recorded.posted.length;
  responses.showWarningMessage.push("Run");
  await webview.__receive(view.postedOf("readiness-run-action")[0]);
  assert.deepEqual(
    recorded.executeCommand.filter(([command]) => command === "openphysics.runProviderSetupAction"),
    [["openphysics.runProviderSetupAction", FIX.id]],
  );
  assert.equal(recorded.showErrorMessage.length, 0);

  await webview.__receive({ type: "readiness-run-action", actionId: "codex.not_offered" });
  assert.equal(
    recorded.executeCommand.filter(([command]) => command === "openphysics.runProviderSetupAction").length,
    1,
  );
  assert.equal(panelPosts("readiness-action-ended", from).length, 2);
  view.close();
});


test("proposals in another group leave the drawn Readiness rows and their focus alone", async t => {
  const view = await readinessPage();
  t.after(() => view.close());
  const row = view.need<HTMLElement>('[data-check="alpha"]');
  row.tabIndex = 0;
  row.focus();
  view.dispatch(proposalFrame({ "workflow.max_rounds": 5 }));
  assert.equal(view.need('[data-check="alpha"]'), row);
  assert.equal(view.dom.window.document.activeElement, row);
  assert.equal(view.query("[data-staged-key]"), null);
});

test("setting and readiness focus replace one another's pending targets", async t => {
  const loading = { type: "host-loading", hostLoading: true, hostCurrent: false };
  const view = await openSettingsDom({ resolved, hostFrame: loading });
  t.after(() => view.close());
  const scrolls = stubScroll(view);
  const focusSetting = { type: "focus-setting", name: "workflow.max_rounds", group: "workflow" };
  const focusReadiness = { type: "focus-readiness", checkId: "alpha" };
  view.dispatch(focusSetting);
  view.dispatch(focusReadiness);
  view.dispatch(current());
  assert.equal(view.need("#group-title").textContent, "Readiness");
  assert.deepEqual(scrolls, ["?", "alpha"]);

  view.dispatch({ type: "host-disconnected" });
  view.dispatch(loading);
  view.dispatch(focusReadiness);
  view.dispatch(focusSetting);
  view.dispatch(current());
  assert.equal(view.need("#group-title").textContent, "Workflow");
  view.click('[data-group="readiness"]');
  assert.deepEqual(scrolls, ["?", "alpha", "?", "?"]);
});
