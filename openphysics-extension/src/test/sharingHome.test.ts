import { strict as assert } from "node:assert";
import { test } from "node:test";
import { JSDOM } from "jsdom";
import { createSharingHome } from "../webview/sharing/home";
import { edgeRoles, fullAncestry, fullAncestryIncomplete, laneKey, layoutLineage, orderLineage, traceAncestry, type LineageRow, type HomeState } from "../webview/sharing/lineage";

const row = (id: string, fields: Partial<LineageRow> = {}): LineageRow => ({checkpoint_id: id, arrival: "complete", detail: null, collaborator_name: "Ada", created_at: null, note: {label: id, message: ""}, source_edges: [], ...fields});
const base = row("base", {created_at: "2030-01-01"});
const child = row("child", {created_at: "2020-01-01", source_edges: [{source: "base", kind: "full", order: 2, adopted_scope: [], considered_scope: [], considered_kind: "units"}]});
const draft = {base: {checkpoint_id: "base", scope: []}, scope: [], pending_sources: [{source: "child", kind: "units" as const, research_published: true}]};

test("lineage orders children before known sources and retains merged roles", () => {
  assert.deepEqual(edgeRoles(child.source_edges![0]), ["base", "carry"]);
  assert.deepEqual(orderLineage([base, child]).map(r => r.checkpoint_id), ["child", "base"]);
  const graph = layoutLineage([base, child], draft);
  assert.deepEqual(graph.edges.filter(e => e.child === "child").map(e => e.role), ["base", "carry"]);
  assert.equal(graph.drawable.filter(e => e.child === "child").length, 2);
  assert.notEqual(graph.drawable[0].path, graph.drawable[1].path);
});

test("an adopted rail stays straight along an empty lane and routes around an intervening node", () => {
  const localBase = row("base", {locally_published: true});
  const remote = row("intervening", {created_at: "2030-01-01"});
  const local = {...remote, locally_published: true};
  const adoption = {...draft, pending_sources: []};
  const plain = layoutLineage([localBase, remote], adoption);
  const detour = layoutLineage([localBase, local], adoption);
  assert.equal(plain.drawable[0].path, "M 22 28 L 22 140");
  assert.match(detour.drawable[0].path!, /C .* L .* C /);
});

test("full ancestry, carry, missing sources and names retain distinct meanings", () => {
  const missing = row("missing-child", {source_edges: [{source: "absent", kind: "full", order: 1}]});
  assert.deepEqual([...fullAncestry([base, child], draft)], ["base"]);
  assert.ok(traceAncestry([base, child], draft, "workspace").has("child"));
  assert.equal(layoutLineage([missing], null).edges[0].source, "absent");
  assert.equal(layoutLineage([missing], null).drawable.length, 0);
  assert.equal(fullAncestryIncomplete([missing], {base: {checkpoint_id: "missing-child", scope: []}, scope: [], pending_sources: []}), true);
  assert.equal(laneKey(row("local", {locally_published: true, collaborator_name: "Other"})), "workspace");
  assert.equal(laneKey(row("remote", {collaborator_name: "Ada"})), "name:Ada");
  assert.deepEqual(orderLineage([row("z"), row("a")]).map(r => r.checkpoint_id), ["a", "z"]);
});

test("home keeps its editable slots mounted and exposes complete and incomplete actions", () => {
  const dom = new JSDOM("<div id='home'></div>", {url: "https://example.test"});
  const oldWindow = global.window, oldDocument = global.document;
  Object.assign(global, {window: dom.window, document: dom.window.document});
  try {
    const calls: Record<string, unknown>[] = [], selections: string[] = [];
    const home = createSharingHome(dom.window.document.getElementById("home")!, {post: m => calls.push(m), select: id => selections.push(id)});
    const input = dom.window.document.createElement("input"); input.value = "unsent"; home.workspacePublishSlot.appendChild(input);
    const state: HomeState = {selected: "o", origins: [{origin_id: "o", label: "Share", available: true, folder: "/share", audience: "collaborators"}], checkpoints: [base, child, row("bad", {arrival: "invalid", detail: "Bad manifest"})], draft, attentionIds: ["child"]};
    home.update(state);
    assert.match(dom.window.document.querySelector('.sh-home-row[data-id="workspace"] small')!.textContent!, /1 source in your draft/);
    (dom.window.document.querySelector('[data-home-act="compare"]') as HTMLButtonElement).click();
    assert.deepEqual(calls.at(-1), {type: "diff", left: "workspace", right: "base"});
    const select = (id: string) => (dom.window.document.querySelector(`.sh-home-row[data-id='${id}']`) as HTMLButtonElement).click();
    select("child");
    assert.equal(selections.at(-1), "child");
    const pending = dom.window.document.querySelector<HTMLElement>(".sh-home-detail-body .sh-home-chip.pending")!;
    assert.equal(pending.textContent, "Personal material not yet pushed");
    assert.match(pending.title, /research state has been pushed.*later Push/);
    const move = dom.window.document.querySelector('[data-home-act="move"]') as HTMLButtonElement;
    move.dispatchEvent(new dom.window.MouseEvent("pointerover", {bubbles: true}));
    assert.ok(dom.window.document.querySelector(".sh-home-edge.ghost.base"));
    assert.ok(dom.window.document.querySelector(".sh-home-edge.leaving"));
    move.dispatchEvent(new dom.window.MouseEvent("pointerout", {bubbles: true}));
    home.update({...state, pushPreview: {manifest: {provenance: [{source: "base", kind: "full", order: 0}]}}});
    assert.equal(dom.window.document.querySelectorAll(".sh-home-edge.sealing").length, 1);
    const trace = dom.window.document.querySelector('[data-home-act="trace"]') as HTMLButtonElement;
    trace.focus(); trace.click();
    assert.equal((dom.window.document.activeElement as HTMLElement).dataset.homeAct, "trace");
    (dom.window.document.querySelector('[data-home-act="pull"]') as HTMLButtonElement).click();
    assert.deepEqual(calls.at(-1), {type: "pull_preview", checkpoint: "child"});
    const pull = dom.window.document.querySelector('[data-home-act="pull"]') as HTMLButtonElement;
    pull.focus();
    home.update(state);
    assert.equal((dom.window.document.activeElement as HTMLElement).dataset.homeAct, "pull");
    assert.equal(input.value, "unsent"); assert.equal(home.workspacePublishSlot.firstElementChild, input);
    assert.ok(home.workspaceDraftSlot.closest(".sh-home-detail-scroll"));
    assert.equal(home.workspacePublishSlot.closest(".sh-home-detail-scroll"), null);
    home.update({...state, comparison: {
      checkpoint: "child", base: {left: "base", right: "child", families: {}, database_warning: null},
      excerpt: {name: "Result", field: "content", payload: "A **scientific** note"},
      excerptError: "Another excerpt could not be read.",
    }});
    assert.equal(dom.window.document.querySelector("[data-home-excerpt] strong")!.textContent, "scientific");
    assert.match(dom.window.document.querySelector(".sh-home-detail-body")!.textContent!, /Another excerpt could not be read/);
    select("bad");
    assert.match(dom.window.document.querySelector(".sh-home-detail-body")!.textContent!, /Bad manifest/);
    assert.equal(dom.window.document.querySelector('[data-home-act="pull"]'), null);
    assert.ok(dom.window.document.querySelector('[data-home-act="note"]'));
  } finally { Object.assign(global, {window: oldWindow, document: oldDocument}); dom.window.close(); }
});

test("a selected manifest supplies base roles when the listing has no projection", () => {
  const dom = new JSDOM("<div id='home'></div>", {url: "https://example.test"});
  const oldWindow = global.window, oldDocument = global.document;
  Object.assign(global, {window: dom.window, document: dom.window.document});
  try {
    const home = createSharingHome(dom.window.document.getElementById("home")!, {post: () => {}});
    const legacy = row("child", {source_edges: null});
    const state: HomeState = {selected: "o", origins: [{origin_id: "o", label: "Share", available: true, folder: "/share", audience: "collaborators"}], checkpoints: [base, legacy], draft,
      provenance: {child: [{source: "base", kind: "full", order: 0}]},
      comparison: {checkpoint: "child", base: {left: "base", right: "child", families: {}, database_warning: null}}};
    home.update(state);
    (dom.window.document.querySelector('.sh-home-row[data-id="child"]') as HTMLButtonElement).click();
    assert.ok(dom.window.document.querySelector('[data-home-act="diff-base"]'));
    assert.match(dom.window.document.querySelector(".sh-home-detail-body")!.textContent!, /Built on/);
  } finally { Object.assign(global, {window: oldWindow, document: oldDocument}); dom.window.close(); }
});

test("long histories retain their edges while only a window of rows is rendered", () => {
  const dom = new JSDOM("<div id='home'></div>", {url: "https://example.test", pretendToBeVisual: true});
  const oldWindow = global.window, oldDocument = global.document;
  Object.assign(global, {window: dom.window, document: dom.window.document});
  try {
    const rows = Array.from({length: 350}, (_, i) => row(String(i).padStart(4, "0"), {source_edges: i ? [{source: String(i - 1).padStart(4, "0"), kind: "full", order: 0}] : []}));
    const home = createSharingHome(dom.window.document.getElementById("home")!, {post: () => {}});
    home.update({selected: "o", origins: [{origin_id: "o", label: "Share", available: true, folder: "/share", audience: "collaborators"}], checkpoints: rows, draft: null});
    assert.ok(dom.window.document.querySelectorAll(".sh-home-row").length < 100);
    assert.equal(dom.window.document.querySelectorAll(".sh-home-svg path").length, 349);
    assert.match(dom.window.document.querySelector(".sh-home-foot")!.textContent!, /Rows 1–71 of 351/);
    const first = dom.window.document.querySelector(".sh-home-row") as HTMLButtonElement;
    first.focus(); first.dispatchEvent(new dom.window.KeyboardEvent("keydown", {key: "End", bubbles: true}));
    assert.equal((dom.window.document.activeElement as HTMLElement).dataset.id, "0000");
  } finally { Object.assign(global, {window: oldWindow, document: oldDocument}); dom.window.close(); }
});

test("Auto uses the panel dimensions and unknown notifications remain unknown", () => {
  const dom = new JSDOM("<div id='home'></div>", {url: "https://example.test"});
  const oldWindow = global.window, oldDocument = global.document;
  Object.assign(global, {window: dom.window, document: dom.window.document});
  try {
    Object.defineProperty(dom.window, "innerWidth", {value: 640, configurable: true});
    Object.defineProperty(dom.window, "innerHeight", {value: 800, configurable: true});
    const home = createSharingHome(dom.window.document.getElementById("home")!, {post: () => {}});
    const layout = dom.window.document.querySelector<HTMLElement>(".sh-home-layout")!;
    const divider = layout.querySelector('[role="separator"]')!;
    home.update({selected: "o", origins: [{origin_id: "o", label: "Share", available: true, folder: "/share", audience: "collaborators"}], checkpoints: [base], draft: {base: {checkpoint_id: "base", scope: []}, scope: [], pending_sources: []}, attentionIds: null});
    assert.equal(layout.dataset.dock, "bottom");
    assert.equal(divider.getAttribute("aria-orientation"), "horizontal");
    assert.match(dom.window.document.querySelector(".sh-home-attention")!.textContent!, /notifications are unavailable/);
    Object.defineProperty(dom.window, "innerHeight", {value: 520, configurable: true});
    dom.window.dispatchEvent(new dom.window.Event("resize"));
    assert.equal(layout.dataset.dock, "right");
    assert.equal(divider.getAttribute("aria-orientation"), "vertical");
  } finally { Object.assign(global, {window: oldWindow, document: oldDocument}); dom.window.close(); }
});

test("the graph key explains each symbol on hover and keyboard focus across updates", () => {
  const dom = new JSDOM("<main id='sharingHome'></main>");
  const oldWindow = global.window, oldDocument = global.document;
  Object.assign(global, {window: dom.window, document: dom.window.document});
  try {
    const home = createSharingHome(dom.window.document.getElementById("sharingHome")!, {post: () => {}});
    const state: HomeState = {selected: "o", origins: [], checkpoints: [base], draft};
    home.update(state);
    const toggle = dom.window.document.querySelector<HTMLButtonElement>('[data-home-act="key"]')!;
    const key = dom.window.document.querySelector<HTMLElement>(".sh-home-key")!;
    assert.equal(toggle.getAttribute("aria-pressed"), "true");
    assert.equal(key.hidden, false);
    const terms = [...key.querySelectorAll<HTMLElement>('[role="term"]')];
    assert.equal(terms.length, 9);
    for (const term of terms) {
      assert.equal(term.tabIndex, 0);
      assert.ok(term.title);
      const description = dom.window.document.getElementById(term.getAttribute("aria-describedby")!);
      assert.equal(description?.getAttribute("role"), "tooltip");
      assert.equal(description?.textContent, term.title);
    }
    const carried = terms.find(term => term.getAttribute("aria-label") === "carried")!;
    assert.match(carried.title, /Specific items.*Move Base/);
    const inHistory = terms.find(term => term.getAttribute("aria-label") === "in your history")!;
    assert.match(inHistory.title, /whole-checkpoint Pulls.*reject individual changes.*available to Pull/);
    carried.focus();
    home.update({...state, attentionIds: ["base"]});
    assert.equal(dom.window.document.activeElement, carried);
    carried.dispatchEvent(new dom.window.KeyboardEvent("keydown", {key: "Escape", bubbles: true}));
    assert.equal(dom.window.document.activeElement, toggle);
    toggle.click();
    assert.equal(toggle.getAttribute("aria-pressed"), "false");
    assert.equal(key.hidden, true);
  } finally { Object.assign(global, {window: oldWindow, document: oldDocument}); dom.window.close(); }
});

test("the byline copies the full ID across busy, disconnected and refreshed detail views", () => {
  const dom = new JSDOM("<main id='sharingHome'></main>");
  const oldWindow = global.window, oldDocument = global.document;
  Object.assign(global, {window: dom.window, document: dom.window.document});
  try {
    const calls: unknown[] = [];
    const home = createSharingHome(document.querySelector("main")!, {post: message => calls.push(message)});
    const id = "b".repeat(64);
    const state: HomeState = {selected: "o", origins: [{origin_id: "o", label: "Group", available: true, folder: null, audience: "group"}], checkpoints: [row(id)], draft};
    home.update(state);
    document.querySelector<HTMLButtonElement>(`.sh-home-row[data-id="${id}"]`)!.click();
    for (const extra of [{}, {busy: true}, {loadErrors: {origins: "offline"}}]) {
      home.update({...state, ...extra});
      const copy = document.querySelector<HTMLButtonElement>(".sh-home-byline button")!;
      assert.equal(copy.type, "button");
      assert.equal(copy.getAttribute("aria-label"), "Copy full ID " + id);
      assert.equal(copy.title, "Copy full ID\n" + id);
      assert.equal(copy.textContent, id.slice(0, 12));
      assert.equal(copy.disabled, false);
      copy.focus();
      const before = calls.length;
      copy.click();
      assert.deepEqual(calls.slice(before), [{type: "copy_checkpoint_id", checkpoint: id}]);
      home.update(state);
      assert.equal((document.activeElement as HTMLElement).dataset.homeAct, "copy-id");
    }
  } finally { Object.assign(global, {window: oldWindow, document: oldDocument}); dom.window.close(); }
});
