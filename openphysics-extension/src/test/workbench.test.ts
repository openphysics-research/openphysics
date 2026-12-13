import { strict as assert } from "node:assert";
import { beforeEach, describe, it } from "node:test";
import { JSDOM } from "jsdom";

import { DEFAULT_GRAPH_READER_LAYOUT } from "../graphReaderLayout";
import { humanizeLabel } from "../labels";
import { buildScene, GraphPayloadNode, Scene, SceneStage, TargetPayload } from "../webview/graph/scene";
import { deriveSets } from "../webview/graph/policy";
import { ReaderCameraSnapshot, ReaderSubject, WorkbenchHost, createWorkbench } from "../webview/graph/workbench";
import { fixturePayload, loadFixture } from "./graphFixture";
import { nodeInspectorClientScript } from "../nodeInspectorView";
import { installSmartFieldRuntime } from "./smartFieldRuntime";

const fixture = loadFixture();
const { scene } = buildScene(fixturePayload(fixture));
const sets = deriveSets(scene);

const FLAG_TIP = "AP_RESULT_LEMMA_X0_IDENTITY_ESTIMATE_IDENTITY";
const LOCKED = "BANODESA_VECTOR_MAP_ESTIMATE_FUNCTION_COEFFICIENT";
const INHERITED = "ABNODE_2024_X2_PRODUCT_TO_IN_REPRESENTATION_FORMULA";

interface Call {
  method: string;
  args: unknown[];
}

beforeEach(() => { delete (globalThis as Record<string, unknown>).ResizeObserver; });

function setup(applyInitialScene = true, viewport?: { width: number; height: number }) {
  const dom = new JSDOM("<body><div id='host'></div></body>");
  (globalThis as Record<string, unknown>).document = dom.window.document;
  let onResize = () => {};
  const dimensions = { width: viewport?.width ?? 0, height: viewport?.height ?? 0 };
  if (viewport) {
    (globalThis as Record<string, unknown>).ResizeObserver = class {
      constructor(callback: () => void) { onResize = callback; }
      observe() {}
    };
  }
  const calls: Call[] = [];
  const host: WorkbenchHost = {
    fetchNode: (...args) => calls.push({ method: "fetchNode", args }),
    fetchContext: (...args) => calls.push({ method: "fetchContext", args }),
    saveText: (...args) => calls.push({ method: "saveText", args }),
    action: (...args) => calls.push({ method: "action", args }),
    openInspector: (...args) => calls.push({ method: "openInspector", args }),
    openTarget: (...args) => calls.push({ method: "openTarget", args }),
    openProposal: (...args) => calls.push({ method: "openProposal", args }),
    navigate: (...args) => calls.push({ method: "navigate", args }),
    reveal: (...args) => calls.push({ method: "reveal", args }),
    subjectChanged: (...args) => calls.push({ method: "subjectChanged", args }),
    openLiterature: (...args) => calls.push({ method: "openLiterature", args }),
    highlight: (...args) => calls.push({ method: "highlight", args }),
    layoutChanged: (...args) => calls.push({ method: "layoutChanged", args }),
    copy: (...args) => calls.push({ method: "copy", args }),
    closed: () => calls.push({ method: "closed", args: [] }),
  };
  const container = dom.window.document.getElementById("host") as unknown as HTMLElement;
  Object.defineProperties(container, {
    clientWidth: { get: () => dimensions.width },
    clientHeight: { get: () => dimensions.height },
  });
  const wb = createWorkbench(container, host, {
    render(tex, element) {
      element.textContent = `[tex:${tex}]`;
    },
  });
  if (applyInitialScene) wb.applyScene(scene, sets);
  return { dom, wb, host, calls, resize(width: number, height: number) {
    dimensions.width = width;
    dimensions.height = height;
    onResize();
  } };
}

function pointerEvent(
  dom: JSDOM,
  type: string,
  init: MouseEventInit,
  pointerId = 1,
): MouseEvent {
  const event = new dom.window.MouseEvent(type, init);
  Object.defineProperty(event, "pointerId", { value: pointerId });
  return event;
}

function placedGoal(base: Scene, target: TargetPayload, placedId: string): Scene {
  const source = base.regions.find((item) => item.kind === "target")!;
  return {
    ...base,
    regions: [
      ...base.regions.filter((item) => item !== source),
      { ...source, id: placedId, targetId: target.id, label: target.label, state: target.state,
        deliverables: [...(target.deliverables ?? [])] },
    ],
  };
}

describe("reader navigation history", () => {
  it("activates every subject kind, including same-subject opens and history", () => {
    const { wb, host } = setup();
    const activated: ReaderSubject[] = [];
    host.activated = (subject) => activated.push(subject);
    const target: TargetPayload = { id: "unplaced-goal", label: "Unplaced Goal", state: "active" };
    const draft: GraphPayloadNode = { label: "RAW_PLAN", draft_handle: "draft:PLAN", status: "prenode" };
    wb.applyDrafts([draft], [target]);
    const stage = scene.hierarchy.stages[0];
    const region = scene.regions[0];
    wb.showNode(FLAG_TIP);
    wb.showStage(stage);
    wb.showRegion(region);
    wb.showTarget(target.id);
    wb.showDraft("draft:PLAN");
    wb.showDraft("draft:PLAN");
    wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.click();
    wb.element.querySelector<HTMLButtonElement>('[data-reader-history="forward"]')!.click();
    assert.deepEqual(activated, [
      { kind: "node", id: FLAG_TIP }, { kind: "stage", id: stage.id },
      { kind: "region", id: region.targetId ?? region.id }, { kind: "region", id: target.id },
      { kind: "draft", id: "draft:PLAN" }, { kind: "draft", id: "draft:PLAN" },
      { kind: "region", id: target.id }, { kind: "draft", id: "draft:PLAN" },
    ]);
    wb.close();
    assert.equal(activated.length, 8, "closing the reader is not a new selection");
  });

  it("starts a different subject at the top and restores each visit's scroll and camera", () => {
    const { wb, host, calls } = setup();
    const activated: ReaderSubject[] = [];
    host.activated = (subject) => activated.push(subject);
    let camera: ReaderCameraSnapshot = { pan: { x: 1, y: 2 }, zoom: 1 };
    host.captureCamera = () => camera;
    host.restoreCamera = (snapshot) => { camera = snapshot; };
    wb.showNode(FLAG_TIP);
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 42;
    camera = { pan: { x: 10, y: 20 }, zoom: 2 };
    wb.showNode(LOCKED);
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 0);
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 17;
    camera = { pan: { x: 30, y: 40 }, zoom: 3 };

    wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.click();
    assert.equal(wb.currentLabel(), FLAG_TIP);
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 42);
    assert.deepEqual(camera, { pan: { x: 10, y: 20 }, zoom: 2 });
    // A browser can clamp the preview's scroll before the full statement lands.
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 0;
    wb.applyContext(FLAG_TIP, { cumulative_variables: {} });
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 42);
    wb.applyDetail(FLAG_TIP, { node: { content: "Loaded after Back" } }, null);
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 42);

    wb.element.querySelector<HTMLButtonElement>('[data-reader-history="forward"]')!.click();
    assert.equal(wb.currentLabel(), LOCKED);
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 17);
    assert.deepEqual(camera, { pan: { x: 30, y: 40 }, zoom: 3 });
    assert.equal(calls.filter((call) => call.method === "navigate").length, 0, "history activation does not reopen through node navigation");
    assert.deepEqual(activated, [
      { kind: "node", id: FLAG_TIP }, { kind: "node", id: LOCKED },
      { kind: "node", id: FLAG_TIP }, { kind: "node", id: LOCKED },
    ]);
    assert.deepEqual(calls.filter((call) => call.method === "subjectChanged").map((call) => call.args[0]), [
      { kind: "node", id: FLAG_TIP }, { kind: "node", id: LOCKED },
      { kind: "node", id: FLAG_TIP }, { kind: "node", id: LOCKED },
    ]);
  });

  it("keeps an active editor and scroll when the same subject is opened again", () => {
    const { wb, calls, dom, host } = setup();
    const activated: ReaderSubject[] = [];
    host.activated = (subject) => activated.push(subject);
    wb.showNode(FLAG_TIP);
    wb.applyDetail(FLAG_TIP, { node: { content: "Before" } }, null);
    wb.element.querySelector<HTMLElement>("[data-statement] .op-sf-view")!.click();
    const editor = wb.element.querySelector<HTMLTextAreaElement>("[data-statement] textarea")!;
    editor.value = "Still writing";
    editor.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    editor.setSelectionRange(2, 4);
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 63;
    wb.showNode(FLAG_TIP);
    assert.equal(wb.element.querySelector("[data-statement] textarea"), editor);
    assert.deepEqual(activated, [{ kind: "node", id: FLAG_TIP }, { kind: "node", id: FLAG_TIP }],
      "reopening the same subject still commits the explicit selection");
    assert.equal(editor.value, "Still writing");
    assert.equal(editor.selectionStart, 2);
    assert.equal(editor.selectionEnd, 4);
    assert.equal(dom.window.document.activeElement, editor);
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 63);
    assert.equal(calls.filter((call) => call.method === "saveText").length, 0);
    assert.equal(wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.disabled, true);
    dom.window.close();
  });

  it("discards the forward branch after meaningful navigation and retains cross-kind visits", () => {
    const { wb } = setup();
    wb.showNode(FLAG_TIP);
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 21;
    wb.showStage(scene.hierarchy.stages[0]);
    wb.showRegion(scene.regions[0]);
    wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.click();
    assert.match(wb.element.querySelector('[aria-label="Reader path"]')!.textContent!, /Stage:/);
    wb.showNode(LOCKED);
    assert.equal(wb.element.querySelector<HTMLButtonElement>('[data-reader-history="forward"]')!.disabled, true);
    wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.click();
    wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.click();
    assert.equal(wb.currentLabel(), FLAG_TIP);
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 21);
  });

  it("bounds history at 50 visits and excludes same-subject refreshes", () => {
    const { wb } = setup();
    for (let i = 0; i < 55; i++) {
      wb.showNode(`HISTORY_${i}`);
      wb.showNode(`HISTORY_${i}`);
    }
    let traversals = 0;
    while (!wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.disabled) {
      wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.click();
      traversals++;
    }
    assert.equal(traversals, 49);
    assert.equal(wb.currentLabel(), "HISTORY_5");
  });

  it("keeps a closed passage's position without recording a duplicate visit", () => {
    const { wb, calls } = setup();
    wb.showNode(FLAG_TIP);
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 31;
    wb.close();
    assert.deepEqual(calls.filter((call) => call.method === "subjectChanged").at(-1)?.args, [null]);
    wb.showNode(FLAG_TIP);
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 31);
    assert.equal(wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.disabled, true);
  });
});

describe("uncurated reader subjects", () => {
  const prenode: GraphPayloadNode = {
    label: "RAW_PRENODE", draft_handle: "draft:PLAN", status: "prenode", draft_resolution_state: "open",
    description: "A plan with $x^2$", content_preview: "Preview", dependencies: [LOCKED], target_id: "hidden-goal",
  };

  it("reads and edits an unplaced prenode using its backend label while retaining its Goal", () => {
    const { wb, calls, dom } = setup(false);
    wb.applyDrafts([prenode], [{ id: "hidden-goal", label: "Hidden Goal", state: "active" }]);
    wb.showDraft("draft:PLAN");
    assert.equal(wb.currentLabel(), "RAW_PRENODE");
    assert.equal(wb.element.querySelector(".wb-title")!.textContent, "Plan");
    assert.equal((wb.element.querySelector(".wb-title") as HTMLElement).dataset.copy, "RAW_PRENODE");
    assert.match(wb.element.querySelector('[aria-label="Reader path"]')!.textContent!, /Uncurated Stage: Plan/);
    assert.deepEqual(calls.find((call) => call.method === "fetchNode")?.args, ["RAW_PRENODE"]);
    assert.match(wb.element.querySelector('[aria-label="Reader path"]')!.textContent!, /Goal: Hidden Goal/);
    assert.match(wb.element.querySelector("[data-stage-description]")!.textContent!, /\[tex:x\^2\]/);
    assert.ok(wb.element.querySelector(`[data-nav="${LOCKED}"]`));
    wb.applyDetail("RAW_PRENODE", { node: { content: "Before", description: "A description" } }, null);
    wb.element.querySelector<HTMLElement>("[data-stage-statement] .op-sf-view")!.click();
    const editor = wb.element.querySelector<HTMLTextAreaElement>("[data-stage-statement] textarea")!;
    editor.value = "After";
    editor.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    editor.setSelectionRange(1, 3);
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 64;
    wb.applyDrafts([{ ...prenode, description: "Refreshed metadata" }], [{ id: "hidden-goal", label: "Hidden Goal", state: "active" }]);
    wb.applyScene(scene, sets);
    assert.equal(wb.element.querySelector("[data-stage-statement] textarea"), editor);
    assert.equal(editor.value, "After");
    assert.equal(editor.selectionStart, 1);
    assert.equal(editor.selectionEnd, 3);
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 64);
    editor.blur();
    assert.equal((calls.find((call) => call.method === "saveText")?.args[0] as { fieldId: string }).fieldId,
      "node:RAW_PRENODE:content");
    dom.window.close();
  });

  it("resolves references and Goal inventory entries for every prenode without requiring geometry", () => {
    const { wb, calls, host } = setup();
    const activated: ReaderSubject[] = [];
    host.activated = (subject) => activated.push(subject);
    const goal = scene.regions.find((item) => item.kind === "target")!;
    const records = Array.from({ length: 12 }, (_, index) => ({
      ...prenode, label: `RAW_${index}`, draft_handle: `draft:PLAN_${index}`, target_id: goal.targetId ?? goal.id,
      draft_resolution_state: index === 11 ? "resolved" : "open",
    }));
    wb.applyDrafts(records, []);
    wb.showRegion({ ...goal, summary: "Read [the unplaced plan](draft:PLAN_10) and draft:PLAN_11." });
    assert.equal(wb.element.querySelectorAll("[data-reader-draft]").length, 12);
    assert.equal(wb.element.querySelector('[data-reader-draft="draft:PLAN_10"]')!.textContent, "Plan 10");
    wb.element.querySelector<HTMLAnchorElement>('a[data-op-reference="draft:PLAN_10"]')!.click();
    assert.deepEqual(calls.filter((call) => call.method === "reveal").at(-1)?.args, ["draft:PLAN_10"]);
    wb.element.querySelector<HTMLButtonElement>('[data-reader-draft="draft:PLAN_10"]')!.click();
    assert.equal(wb.currentLabel(), "RAW_10");
    assert.deepEqual(activated.at(-1), { kind: "draft", id: "draft:PLAN_10" });
    const activationCount = activated.length;
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 72;
    wb.applyDrafts(records.map((item) => ({ ...item, description: "Refreshed" })), []);
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 72);
    wb.applyScene(scene, sets);
    assert.equal(wb.currentLabel(), "RAW_10");
    assert.equal(activated.length, activationCount, "draft refreshes preserve the current graph selection and locator");
  });

  it("reveals geometry-free draft references from editable prose without adding a reader visit", () => {
    const { wb, calls } = setup(false);
    const other = { ...prenode, label: "RAW_OTHER", draft_handle: "draft:OTHER" };
    wb.applyDrafts([prenode, other, { label: LOCKED, status: "locked" }], []);
    wb.showDraft("draft:PLAN");
    wb.applyDetail(prenode.label, { node: { content: `Read [another plan](draft:OTHER) and [stable result](node:${LOCKED}).` } }, null);
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 37;
    wb.element.querySelector<HTMLAnchorElement>('a[data-op-reference="draft:OTHER"]')!.click();
    assert.deepEqual(calls.filter((call) => call.method === "reveal").at(-1)?.args, ["draft:OTHER"]);
    wb.element.querySelector<HTMLAnchorElement>(`a[data-op-reference="${LOCKED}"]`)!.click();
    assert.deepEqual(calls.filter((call) => call.method === "reveal").at(-1)?.args, [LOCKED]);
    assert.equal(wb.currentLabel(), prenode.label);
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 37);
    assert.equal(wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.disabled, true);
    assert.equal(wb.element.querySelector(".op-sf--editing"), null);
    assert.equal(calls.filter((call) => call.method === "navigate").length, 0);
    wb.showDraft("draft:OTHER");
    wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.click();
    assert.equal(wb.currentLabel(), prenode.label);
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 37);
  });

  it("keeps a resolved Stage's raw prenode label through scene refresh and history traversal", () => {
    const { wb, calls } = setup();
    const record = { ...prenode, draft_resolution_state: "resolved" };
    const stage = { ...scene.hierarchy.stages[0], presentationId: "draft:PLAN", prenodeLabel: "draft:PLAN" };
    const stageScene = { ...scene, hierarchy: { ...scene.hierarchy, stages: [stage] } };
    wb.applyDrafts([record], []);
    wb.applyScene(stageScene, sets);
    wb.showDraft("draft:PLAN");
    assert.equal(wb.currentLabel(), "RAW_PRENODE");
    wb.showNode(LOCKED);
    wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.click();
    assert.equal(wb.currentLabel(), "RAW_PRENODE");
    assert.deepEqual(calls.filter((call) => call.method === "fetchNode").at(-1)?.args, ["RAW_PRENODE"]);
    wb.applyScene(stageScene, sets);
    assert.equal(wb.currentLabel(), "RAW_PRENODE");
  });

  it("promotes a resolved draft when its Stage arrives without creating a visit or losing the editor", () => {
    const { wb, calls, dom, host } = setup(false);
    const activated: ReaderSubject[] = [];
    host.activated = (subject) => activated.push(subject);
    wb.applyDrafts([prenode], []);
    wb.showDraft("draft:PLAN");
    wb.applyDetail(prenode.label, { node: { content: "Before" } }, null);
    wb.element.querySelector<HTMLElement>("[data-stage-statement] .op-sf-view")!.click();
    const editor = wb.element.querySelector<HTMLTextAreaElement>("[data-stage-statement] textarea")!;
    editor.value = "Pending edit";
    editor.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 58;
    wb.applyDrafts([{ ...prenode, draft_resolution_state: "resolved" }], []);
    assert.equal((calls.filter((call) => call.method === "subjectChanged").at(-1)?.args[0] as { kind: string }).kind, "draft");
    const stage = { ...scene.hierarchy.stages[0], presentationId: "draft:PLAN", prenodeLabel: prenode.label };
    wb.applyScene({ ...scene, hierarchy: { ...scene.hierarchy, stages: [stage] } }, sets);
    assert.deepEqual(calls.filter((call) => call.method === "subjectChanged").at(-1)?.args,
      [{ kind: "stage", id: stage.id }]);
    assert.equal(wb.currentLabel(), prenode.label);
    assert.equal(wb.element.querySelector("[data-stage-statement] textarea"), editor);
    assert.equal(editor.value, "Pending edit");
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 58);
    assert.equal(wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.disabled, true);
    assert.deepEqual(activated, [{ kind: "draft", id: "draft:PLAN" }], "curation refresh is not reader activation");
    dom.window.close();
  });
});

describe("semantic Goal reader", () => {
  it("opens a Goal before placement with its authored label and unplaced Stage inventory", () => {
    const { wb, calls, dom } = setup(false);
    const target: TargetPayload = {
      id: "target-before-layout",
      label: "A Human Authored Goal",
      state: "active",
      deliverables: ["A concrete result"],
    };
    const prenode: GraphPayloadNode = {
      label: "RAW_STAGE_RECORD",
      draft_handle: "draft:PLAN_ALPHA",
      status: "prenode",
      draft_resolution_state: "open",
      description: "Stage before geometry",
      content_preview: "",
      dependencies: [],
      target_id: target.id,
    };
    wb.applyDrafts([prenode], [target]);
    wb.showTarget(target.id);

    assert.equal(wb.element.querySelector(".wb-title")!.textContent, target.label,
      "authored Goal labels stay human-readable rather than being humanized as IDs");
    assert.equal((wb.element.querySelector(".wb-title") as HTMLElement).dataset.copy, target.label);
    assert.equal(wb.element.querySelector("[data-region-summary]")!.textContent, "",
      "unplaced TargetPayloads do not invent request text outside their declared contract");
    assert.ok(wb.element.textContent!.includes("A concrete result"));
    assert.ok(wb.element.textContent!.includes("active"));
    assert.ok(wb.element.querySelector('[data-reader-draft="draft:PLAN_ALPHA"]'),
      "semantic Goals include current prenodes even when layout has no Stage surface");
    assert.equal(wb.element.querySelector(".wb-member"), null,
      "an unplaced Goal does not invent a member ledger or geometry");
    assert.deepEqual(calls.filter((call) => call.method === "subjectChanged").at(-1)?.args,
      [{ kind: "region", id: target.id }], "before placement the renderer receives only the semantic Goal ID");

    wb.element.querySelector<HTMLElement>("[data-dashboard]")!.click();
    assert.deepEqual(calls.filter((call) => call.method === "openTarget").at(-1)?.args, [target.id],
      "dashboard navigation uses the raw authored Target ID");
    dom.window.close();
  });

  it("promotes the same Goal visit when geometry arrives and refreshes history metadata", () => {
    const { wb, calls, dom } = setup(false);
    const first: TargetPayload = {
      id: "target-history-first", label: "First Goal", state: "active",
      deliverables: ["Initial result"],
    };
    const second: TargetPayload = { id: "target-history-second", label: "Second Goal", state: "queued", deliverables: [] };
    wb.applyDrafts([], [first, second]);
    wb.showTarget(first.id);
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 41;
    wb.showTarget(second.id);
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 17;
    wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.click();
    assert.equal(wb.element.querySelector('[aria-current="page"]')!.textContent, "Goal: First Goal");
    assert.equal(wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop, 41);

    const refreshed: TargetPayload = {
      ...first, label: "Refreshed Authored Goal", state: "paused", deliverables: ["Latest result"],
    };
    wb.applyDrafts([], [refreshed, second]);
    assert.equal(wb.element.querySelector('[aria-current="page"]')!.textContent, "Goal: Refreshed Authored Goal");
    assert.ok(wb.element.textContent!.includes("paused"));
    assert.ok(wb.element.textContent!.includes("Latest result"));
    assert.equal(wb.element.querySelector("[data-region-summary]")!.textContent, "",
      "semantic target refresh preserves the empty request until a placed region supplies its summary");
    assert.equal(wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop, 41,
      "metadata refresh keeps the existing visit position");

    const published = placedGoal(scene, refreshed, `aG:${first.id}`);
    wb.applyScene(published, deriveSets(published));
    assert.equal(wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop, 41);
    const placedSummary = published.regions.find((item) => item.kind === "target")!.summary;
    assert.equal(wb.element.querySelector("[data-region-summary]")!.textContent, placedSummary,
      "once placed, the Goal reader uses the placed SceneRegion summary");
    assert.equal(wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.disabled, true,
      "geometry publication does not add a second visit");
    assert.equal(wb.element.querySelector<HTMLButtonElement>('[data-reader-history="forward"]')!.disabled, false);
    assert.deepEqual(calls.filter((call) => call.method === "subjectChanged").at(-1)?.args,
      [{ kind: "region", id: `aG:${first.id}` }], "the renderer switches to the real placed Goal ID");

    wb.element.querySelector<HTMLButtonElement>('[data-reader-history="forward"]')!.click();
    assert.equal(wb.element.querySelector('[aria-current="page"]')!.textContent, "Goal: Second Goal");
    assert.equal(wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop, 17);
    wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.click();
    assert.equal(wb.element.querySelector('[aria-current="page"]')!.textContent, "Goal: Refreshed Authored Goal");
    assert.equal(wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop, 41);

    wb.applyDrafts([], [second]);
    assert.equal(wb.isOpen(), true, "stale scene geometry can keep a Goal open until the next layout publication");
    const removed = { ...published, regions: published.regions.filter((item) => item.targetId !== first.id) };
    wb.applyScene(removed, deriveSets(removed));
    assert.equal(wb.isOpen(), false, "the passage closes once both semantic metadata and its placed region are gone");

    wb.showTarget(second.id);
    assert.equal(wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.disabled, true,
      "removed Goal visits are pruned from Back history");
    dom.window.close();
  });
});

describe("native scene publication", () => {
  it("refreshes a Stage's fetch label without reactivating it", () => {
    const { wb, host } = setup();
    const activated: ReaderSubject[] = [];
    host.activated = (subject) => activated.push(subject);
    const stage = { ...scene.hierarchy.stages[0], prenodeLabel: "OLD_PLAN" };
    const before = { ...scene, hierarchy: { ...scene.hierarchy, stages: [stage] } };
    wb.applyScene(before, sets);
    wb.showStage(stage);
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 31;
    wb.applyScene({ ...before, hierarchy: { ...before.hierarchy,
      stages: [{ ...stage, prenodeLabel: "NEW_PLAN" }] } }, sets);
    assert.equal(wb.currentLabel(), "NEW_PLAN");
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 31);
    assert.deepEqual(activated, [{ kind: "stage", id: stage.id }]);
  });

  it("remaps inactive node visits by stable identity before navigating Back", () => {
    const { wb, calls } = setup();
    const before = { ...scene, nodes: new Map(scene.nodes) };
    before.nodes.set(FLAG_TIP, { ...before.nodes.get(FLAG_TIP)!, id: "inactive-stable-node" });
    wb.applyScene(before, sets);
    wb.showNode(FLAG_TIP);
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 46;
    wb.showNode(LOCKED);
    const renamed = new Map(before.nodes);
    renamed.delete(FLAG_TIP);
    renamed.set("RENAMED_INACTIVE", { ...before.nodes.get(FLAG_TIP)!, label: "RENAMED_INACTIVE" });
    wb.applyScene({ ...before, nodes: renamed }, sets);
    wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.click();
    assert.equal(wb.currentLabel(), "RENAMED_INACTIVE");
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 46);
    assert.deepEqual(calls.filter((call) => call.method === "fetchNode").at(-1)?.args, ["RENAMED_INACTIVE"]);
  });

  it("keeps an inspected node by stable identity through rename and closes on removal", () => {
    const { wb, calls, host } = setup();
    const activated: ReaderSubject[] = [];
    host.activated = (subject) => activated.push(subject);
    const before = { ...scene, nodes: new Map(scene.nodes) };
    before.nodes.set(FLAG_TIP, { ...before.nodes.get(FLAG_TIP)!, id: "stable-node" });
    wb.applyScene(before, sets);
    wb.showNode(FLAG_TIP);
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 27;
    const after = { ...before, nodes: new Map(before.nodes) };
    after.nodes.delete(FLAG_TIP);
    after.nodes.set("RENAMED", { ...before.nodes.get(FLAG_TIP)!, label: "RENAMED" });
    wb.applyScene(after, sets);
    assert.equal(wb.currentLabel(), "RENAMED");
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 27);
    assert.equal(wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.disabled, true,
      "a metadata rename is not navigation");
    assert.ok(calls.some((call) => call.method === "fetchNode" && call.args[0] === "RENAMED"));
    assert.deepEqual(activated, [{ kind: "node", id: FLAG_TIP }], "renames update identity without committing selection");
    const removed = new Map(after.nodes);
    removed.delete("RENAMED");
    wb.applyScene({ ...after, nodes: removed }, sets);
    assert.equal(wb.isOpen(), false);
    assert.equal(wb.element.classList.contains("open"), false);
  });

  it("refreshes region metadata and uses authored target IDs for dashboard actions", () => {
    const { wb, calls, dom } = setup();
    const region = scene.regions.find((item) => item.kind === "target")!;
    wb.showRegion(region);
    const changed = { ...region, targetId: "authored-target", label: "New Goal Title", deliverables: ["New result"] };
    wb.applyScene({ ...scene, regions: scene.regions.map((item) => item.id === region.id ? changed : item) }, sets);
    assert.match(wb.element.textContent ?? "", /New Goal Title/);
    assert.match(wb.element.textContent ?? "", /New result/);
    wb.element.querySelector("[data-dashboard]")!.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    assert.deepEqual(calls.find((call) => call.method === "openTarget")?.args, ["authored-target"]);
    wb.showRegion({ ...changed, targetId: null });
    assert.equal(wb.element.querySelector("[data-dashboard]"), null);
    wb.applyScene({ ...scene, regions: [] }, sets);
    assert.equal(wb.isOpen(), false);
    assert.equal(wb.element.classList.contains("open"), false);
  });

  it("refetches a renamed Stage's details without keeping the old handle", () => {
    const { wb, calls } = setup();
    const stage = scene.hierarchy.stages[0];
    wb.showStage(stage);
    const changed = { ...stage, prenodeLabel: "draft:RENAMED" };
    wb.applyScene({ ...scene, hierarchy: { ...scene.hierarchy, stages: [changed] } }, sets);
    assert.equal(wb.currentLabel(), "draft:RENAMED");
    assert.ok(calls.some((call) => call.method === "fetchNode" && call.args[0] === "draft:RENAMED"));
    wb.applyScene({ ...scene, hierarchy: { ...scene.hierarchy, stages: [] } }, sets);
    assert.equal(wb.isOpen(), false);
    assert.equal(wb.element.classList.contains("open"), false);
  });
});

describe("reader docking and resizing", () => {
  it("keeps a stable accessible separator across content and mode rerenders", () => {
    const { wb, calls } = setup();
    const handle = wb.element.querySelector<HTMLElement>(".wb-resize-handle")!;
    assert.equal(handle.getAttribute("role"), "separator");
    assert.equal(handle.getAttribute("aria-orientation"), "vertical");
    assert.equal(handle.getAttribute("aria-valuemin"), "8");
    assert.equal(handle.getAttribute("aria-valuenow"), "380");

    wb.setLayout({ dock: "right", width: 612, height: 332 });
    wb.showNode(FLAG_TIP);
    wb.applyDetail(FLAG_TIP, { node: { label: FLAG_TIP, content: "updated" } }, null);
    assert.equal(wb.element.querySelector(".wb-resize-handle"), handle);
    assert.equal(wb.element.style.width, "612px");
    assert.equal(wb.element.dataset.readerDock, "right");

    wb.showRegion(scene.regions.find((region) => region.kind === "target")!);
    assert.equal(wb.element.querySelector(".wb-resize-handle"), handle);
    wb.showStage(scene.hierarchy.stages[0]);
    assert.equal(wb.element.querySelector(".wb-resize-handle"), handle);
    assert.equal(wb.element.style.width, "612px");
    assert.equal(calls.some((call) => call.method === "layoutChanged"), false, "restores do not persist");
    const copy = wb.getLayout();
    copy.width = 999;
    assert.equal(wb.getLayout().width, 612, "callers cannot mutate the remembered layout");
  });

  it("changes dock without replacing the passage, editor, history, or camera", () => {
    const { wb, calls, host, dom } = setup(true, { width: 1200, height: 800 });
    host.captureCamera = () => {
      calls.push({ method: "captureCamera", args: [] });
      return { pan: { x: 10, y: 20 }, zoom: 2 };
    };
    host.restoreCamera = (...args) => calls.push({ method: "restoreCamera", args });
    wb.showNode(LOCKED);
    wb.showNode(FLAG_TIP);
    wb.applyDetail(FLAG_TIP, { node: { content: "Before" } }, null);
    wb.element.querySelector<HTMLElement>("[data-statement] .op-sf-view")!.click();
    const editor = wb.element.querySelector<HTMLTextAreaElement>("[data-statement] textarea")!;
    editor.value = "Still writing";
    editor.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    editor.setSelectionRange(2, 4);
    const body = wb.element.querySelector<HTMLElement>(".wb-body")!;
    body.scrollTop = 63;
    const back = wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!;
    const position = wb.element.querySelector<HTMLSelectElement>('[aria-label="Reader position"]')!;
    assert.deepEqual([...position.options].map((option) => option.text), ["Auto", "Right", "Bottom"]);
    calls.length = 0;

    for (const dock of ["bottom", "right"]) {
      position.value = dock;
      position.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
      if (dock === "bottom") {
        const handle = wb.element.querySelector<HTMLElement>(".wb-resize-handle")!;
        handle.dispatchEvent(pointerEvent(dom, "pointerdown", { bubbles: true, button: 0, clientY: 500 }));
        handle.dispatchEvent(pointerEvent(dom, "pointermove", { bubbles: true, clientY: 450 }));
        editor.dispatchEvent(new dom.window.KeyboardEvent("keydown", { bubbles: true, key: "Escape" }));
        assert.equal(wb.element.style.height, "320px");
      }
      assert.equal(wb.getDock(), dock);
      assert.equal(wb.element.dataset.readerDock, dock);
      assert.equal(wb.element.querySelector(".wb-body"), body);
      assert.equal(body.scrollTop, 63);
      assert.equal(wb.element.querySelector("[data-statement] textarea"), editor);
      assert.equal(editor.value, "Still writing");
      assert.equal(editor.selectionStart, 2);
      assert.equal(editor.selectionEnd, 4);
      assert.equal(dom.window.document.activeElement, editor);
      assert.equal(wb.element.querySelector('[data-reader-history="back"]'), back);
      assert.equal(back.disabled, false);
      assert.equal(wb.currentLabel(), FLAG_TIP);
    }
    assert.deepEqual(calls, [
      { method: "layoutChanged", args: [{ dock: "bottom", width: 380, height: 320 }] },
      { method: "layoutChanged", args: [{ dock: "right", width: 380, height: 320 }] },
    ]);
    dom.window.close();
  });

  it("responds to the parent viewport without rewriting preferences or the passage", () => {
    const { wb, calls, host, resize } = setup(true, { width: 1200, height: 800 });
    wb.setLayout({ dock: "auto", width: 1100, height: 700 });
    wb.showNode(FLAG_TIP);
    const body = wb.element.querySelector<HTMLElement>(".wb-body")!;
    body.scrollTop = 57;
    calls.length = 0;
    host.geometryChanged = () => calls.push({ method: "geometryChanged", args: [] });
    assert.equal(wb.element.style.width, "1040px");

    for (const [width, height, dock, extent] of [
      [800, 800, "bottom", 580], [850, 400, "right", 690],
      [900, 800, "right", 740], [899, 420, "bottom", 200],
      [800, 1000, "bottom", 700], [1200, 800, "right", 1040],
    ] as const) {
      resize(width, height);
      assert.equal(wb.getDock(), dock);
      assert.equal(wb.element.style[dock === "right" ? "width" : "height"], `${extent}px`);
      assert.equal(wb.element.querySelector(".wb-body"), body);
      assert.equal(body.scrollTop, 57);
      assert.deepEqual(wb.getLayout(), { dock: "auto", width: 1100, height: 700 });
    }
    resize(1200, 800);
    assert.equal(calls.length, 6, "unchanged geometry does not notify again");
    assert.ok(calls.every((call) => call.method === "geometryChanged"));
    assert.equal(wb.element.querySelector<HTMLSelectElement>(".wb-position")!.value, "auto");
  });

  it("remembers width and height independently and resizes on the active keyboard axis", () => {
    const { wb, calls, dom } = setup(true, { width: 1200, height: 800 });
    wb.setLayout({ dock: "right", width: 500, height: 300 });
    wb.showNode(FLAG_TIP);
    const handle = wb.element.querySelector<HTMLElement>(".wb-resize-handle")!;
    const position = wb.element.querySelector<HTMLSelectElement>(".wb-position")!;
    handle.dispatchEvent(new dom.window.KeyboardEvent("keydown", { bubbles: true, key: "ArrowLeft" }));
    position.value = "bottom";
    position.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    assert.equal(wb.element.style.width, "100%");
    assert.equal(wb.element.style.height, "300px");
    assert.equal(handle.getAttribute("aria-orientation"), "horizontal");
    assert.equal(handle.getAttribute("aria-valuemin"), "120");
    handle.dispatchEvent(new dom.window.KeyboardEvent("keydown", { bubbles: true, key: "ArrowLeft" }));
    handle.dispatchEvent(new dom.window.KeyboardEvent("keydown", { bubbles: true, key: "ArrowUp" }));
    handle.dispatchEvent(new dom.window.KeyboardEvent("keydown", { bubbles: true, key: "ArrowDown" }));
    position.value = "right";
    position.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    assert.equal(wb.element.style.width, "516px");
    assert.equal(wb.element.style.height, "");
    assert.deepEqual(calls.filter((call) => call.method === "layoutChanged").map((call) => call.args[0]), [
      { dock: "right", width: 516, height: 300 }, { dock: "bottom", width: 516, height: 300 },
      { dock: "bottom", width: 516, height: 316 }, { dock: "bottom", width: 516, height: 300 },
      { dock: "right", width: 516, height: 300 },
    ]);
  });

  it("caps a right drag to leave canvas space and persists once on release", () => {
    const { wb, calls, host, dom } = setup(true, { width: 1000, height: 800 });
    wb.setLayout({ ...DEFAULT_GRAPH_READER_LAYOUT, dock: "right" });
    host.geometryChanged = () => calls.push({ method: "geometryChanged", args: [] });
    const handle = wb.element.querySelector<HTMLElement>(".wb-resize-handle")!;
    handle.dispatchEvent(pointerEvent(dom, "pointerdown", { bubbles: true, button: 0, clientX: 400 }));
    handle.dispatchEvent(pointerEvent(dom, "pointermove", { bubbles: true, clientX: -720 }, 2));
    assert.equal(wb.element.style.width, "380px", "a different pointer cannot resize the reader");
    handle.dispatchEvent(pointerEvent(dom, "pointermove", { bubbles: true, clientX: -720 }));
    assert.equal(wb.element.style.width, "840px");
    assert.equal(handle.getAttribute("aria-valuemax"), "840");
    assert.equal(dom.window.document.body.classList.contains("wb-resizing"), true);
    assert.deepEqual(calls, [{ method: "geometryChanged", args: [] }]);

    handle.dispatchEvent(pointerEvent(dom, "pointerup", { bubbles: true, clientX: -720 }));
    assert.equal(dom.window.document.body.classList.contains("wb-resizing"), false);
    assert.deepEqual(calls.filter((call) => call.method === "layoutChanged"), [
      { method: "layoutChanged", args: [{ dock: "right", width: 840, height: 320 }] },
    ]);
  });

  it("restores the requested width on pointer cancellation, including a clamped starting width", () => {
    const { wb, calls, dom } = setup(true, { width: 1000, height: 800 });
    wb.setLayout({ dock: "right", width: 1000, height: 320 });
    const handle = wb.element.querySelector<HTMLElement>(".wb-resize-handle")!;
    handle.dispatchEvent(pointerEvent(dom, "pointerdown", { bubbles: true, button: 0, clientX: 100 }));
    handle.dispatchEvent(pointerEvent(dom, "pointermove", { bubbles: true, clientX: 1000 }));
    assert.equal(wb.element.style.width, "8px");
    handle.dispatchEvent(pointerEvent(dom, "pointercancel", { bubbles: true, clientX: 1000 }));
    assert.equal(wb.element.style.width, "840px");
    assert.equal(wb.getLayout().width, 1000);
    assert.equal(dom.window.document.body.classList.contains("wb-resizing"), false);
    assert.equal(calls.some((call) => call.method === "layoutChanged"), false);
  });

  it("drags the bottom edge vertically and cancels with Escape before committing another drag", () => {
    const { wb, calls, dom } = setup(true, { width: 800, height: 800 });
    const handle = wb.element.querySelector<HTMLElement>(".wb-resize-handle")!;
    handle.dispatchEvent(pointerEvent(dom, "pointerdown", { bubbles: true, button: 0, clientY: 500 }));
    handle.dispatchEvent(pointerEvent(dom, "pointermove", { bubbles: true, clientY: 100, clientX: -900 }));
    assert.equal(wb.element.style.height, "580px");
    assert.equal(dom.window.document.body.classList.contains("wb-resizing-bottom"), true);
    dom.window.document.dispatchEvent(new dom.window.KeyboardEvent("keydown", { bubbles: true, key: "Escape" }));
    handle.dispatchEvent(pointerEvent(dom, "pointerup", { bubbles: true, clientY: 100 }));
    assert.equal(wb.element.style.height, "320px");
    assert.equal(dom.window.document.body.classList.contains("wb-resizing-bottom"), false);
    assert.equal(calls.some((call) => call.method === "layoutChanged"), false);

    handle.dispatchEvent(pointerEvent(dom, "pointerdown", { bubbles: true, button: 0, clientY: 500 }));
    handle.dispatchEvent(pointerEvent(dom, "pointermove", { bubbles: true, clientY: 900 }));
    assert.equal(wb.element.style.height, "120px");
    handle.dispatchEvent(pointerEvent(dom, "pointerup", { bubbles: true, clientY: 900 }));
    assert.deepEqual(calls.filter((call) => call.method === "layoutChanged"), [
      { method: "layoutChanged", args: [{ dock: "auto", width: 380, height: 120 }] },
    ]);
  });

  it("allows a smaller bottom minimum in short viewports without changing its requested size", () => {
    const { wb, calls, dom, resize } = setup(true, { width: 800, height: 800 });
    const handle = wb.element.querySelector<HTMLElement>(".wb-resize-handle")!;
    wb.setLayout({ dock: "right", width: 1, height: 1 });
    assert.equal(wb.element.style.width, "8px");
    handle.dispatchEvent(new dom.window.KeyboardEvent("keydown", { bubbles: true, key: "ArrowRight" }));
    wb.setLayout({ dock: "bottom", width: 1, height: 1 });
    assert.equal(wb.element.style.height, "120px");
    handle.dispatchEvent(new dom.window.KeyboardEvent("keydown", { bubbles: true, key: "ArrowDown" }));
    assert.equal(calls.some((call) => call.method === "layoutChanged"), false);
    handle.dispatchEvent(new dom.window.KeyboardEvent("keydown", { bubbles: true, key: "ArrowUp" }));
    resize(800, 260);
    assert.equal(wb.element.style.height, "120px", "keep the reader controls usable when both minima cannot fit");
    assert.equal(handle.getAttribute("aria-valuemin"), "120");
    assert.equal(handle.getAttribute("aria-valuemax"), "120");
    handle.dispatchEvent(new dom.window.KeyboardEvent("keydown", { bubbles: true, key: "ArrowDown" }));
    assert.equal(wb.getLayout().height, 136);
    resize(800, 100);
    assert.equal(wb.element.style.height, "100px", "only a viewport shorter than the reader minimum reduces it");
    assert.equal(handle.getAttribute("aria-valuemin"), "100");
    resize(800, 800);
    assert.equal(wb.element.style.height, "136px");
    assert.equal(calls.filter((call) => call.method === "layoutChanged").length, 1);
  });

  it("reports visibility transitions without persisting them", () => {
    const { wb, host, calls } = setup();
    host.geometryChanged = () => calls.push({ method: "geometryChanged", args: [] });
    wb.showNode(FLAG_TIP);
    wb.showNode(LOCKED);
    wb.close();
    assert.equal(calls.filter((call) => call.method === "geometryChanged").length, 2);
    assert.equal(calls.some((call) => call.method === "layoutChanged"), false);
  });

  it("keeps a pending history scroll restore while the bottom separator is resized", () => {
    const { wb, dom } = setup(true, { width: 800, height: 800 });
    wb.showNode(FLAG_TIP);
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 42;
    wb.showNode(LOCKED);
    wb.element.querySelector<HTMLButtonElement>('[data-reader-history="back"]')!.click();
    wb.element.querySelector<HTMLElement>(".wb-body")!.scrollTop = 0;
    wb.element.querySelector<HTMLElement>(".wb-resize-handle")!.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { bubbles: true, key: "ArrowUp" }),
    );
    wb.applyContext(FLAG_TIP, { cumulative_variables: {} });
    assert.equal(wb.element.querySelector(".wb-body")!.scrollTop, 42);
  });
});

describe("workbench node mode", () => {
  it("renders the humanized title, chips, statement, and dependency cards", () => {
    const { wb } = setup();
    wb.showNode(FLAG_TIP);
    const el = wb.element;
    assert.ok(el.classList.contains("open"));
    assert.ok(el.querySelector(".wb-title")!.textContent!.startsWith("Ap result lemma x0"));
    const chips = [...el.querySelectorAll(".wb-chip")].map((c) => c.textContent);
    assert.ok(chips.includes(scene.nodes.get(FLAG_TIP)!.status));
    assert.ok(chips.includes("⚑ flagged"));
    const tip = scene.nodes.get(FLAG_TIP)!;
    const cards = el.querySelectorAll(".wb-card");
    assert.equal(cards.length, tip.deps.length);
    assert.ok(el.textContent!.includes(tip.flagReason!));
  });

  it("fetches detail + context on open and renders them when they land", () => {
    const { wb, calls } = setup();
    wb.showNode(FLAG_TIP);
    assert.deepEqual(
      calls.map((c) => c.method),
      ["subjectChanged", "fetchNode", "fetchContext"],
    );
    wb.applyDetail(
      FLAG_TIP,
      {
        node: {
          label: FLAG_TIP,
          content: "$K_3$ table",
          variables_introduced: ["K_3"],
          variables_used: ["c_0"],
        },
      },
      null,
    );
    assert.ok(wb.element.querySelector("[data-statement]")!.textContent!.includes("[tex:K_3]"));
    // the real /node/{label}/context shape: cumulative dicts keyed by name
    wb.applyContext(FLAG_TIP, {
      cumulative_variables: { c_0: ["UPSTREAM_A"], L_n: ["UPSTREAM_B"] },
      cumulative_assumptions: { "central charge c > 1": ["UPSTREAM_A"] },
      shadowing_warnings: [{ variable: "c_0" }],
    });
    const scope = wb.element.querySelector(".wb-scope")!;
    assert.ok(scope.textContent!.includes("K_3"), "own introduced variables");
    assert.ok(scope.textContent!.includes("c_0"), "own used variables");
    assert.ok(scope.textContent!.includes("L_n"), "upstream cumulative scope");
    assert.ok(scope.textContent!.includes("central charge"));
    assert.ok(scope.textContent!.includes("1 shadowed variable"));
  });

  it("gates actions by state: tip → update or clear; inherited → upgrade; locked → unlock", () => {
    const { wb } = setup();
    wb.showNode(FLAG_TIP);
    let actions = [...wb.element.querySelectorAll<HTMLElement>("[data-action]")].map(
      (b) => b.dataset.action,
    );
    assert.deepEqual(actions, ["flag", "clear-flag"]);

    wb.showNode(INHERITED);
    actions = [...wb.element.querySelectorAll<HTMLElement>("[data-action]")].map(
      (b) => b.dataset.action,
    );
    assert.deepEqual(actions, ["flag"]);
    assert.ok(wb.element.textContent!.includes("upgrade to tip"));

    wb.showNode(LOCKED);
    actions = [...wb.element.querySelectorAll<HTMLElement>("[data-action]")].map(
      (b) => b.dataset.action,
    );
    assert.deepEqual(actions, ["unlock", "flag"]);

    const verified = [...scene.nodes.values()].find(
      (n) => n.status === "verified" && !n.flagged,
    )!;
    wb.showNode(verified.label);
    actions = [...wb.element.querySelectorAll<HTMLElement>("[data-action]")].map(
      (b) => b.dataset.action,
    );
    assert.deepEqual(actions, ["lock", "flag"]);
  });

  it("never offers a review button — review passes belong to the agent", () => {
    const { wb } = setup();
    for (const label of [FLAG_TIP, LOCKED, INHERITED]) {
      wb.showNode(label);
      const actions = [...wb.element.querySelectorAll<HTMLElement>("[data-action]")].map(
        (b) => b.dataset.action,
      );
      assert.ok(!actions.includes("review"));
    }
    assert.ok(wb.element.textContent!.includes("Reviewer agent"));
  });

  it("card clicks navigate without leaking to the canvas; hover highlights", () => {
    const { wb, calls, dom } = setup();
    wb.showNode(FLAG_TIP);
    let leaked = 0;
    dom.window.document.addEventListener("click", () => {
      leaked += 1;
    });
    const card = wb.element.querySelector<HTMLElement>(".wb-card")!;
    card.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    const nav = calls.find((c) => c.method === "navigate");
    assert.ok(nav);
    assert.equal(nav!.args[0], scene.nodes.get(FLAG_TIP)!.deps[0]);
    assert.equal(leaked, 0, "workbench clicks must not reach document handlers");

    card.dispatchEvent(new dom.window.MouseEvent("mouseenter"));
    card.dispatchEvent(new dom.window.MouseEvent("mouseleave"));
    const highlights = calls.filter((c) => c.method === "highlight").map((c) => c.args[0]);
    assert.deepEqual(highlights, [scene.nodes.get(FLAG_TIP)!.deps[0], null]);
  });

  it("action buttons disable on click and hand the verb to the host", () => {
    const { wb, calls, dom } = setup();
    wb.showNode(FLAG_TIP);
    const button = wb.element.querySelector<HTMLButtonElement>("[data-action='clear-flag']")!;
    assert.equal(button.disabled, true, "Clear waits for the displayed detail");
    wb.applyDetail(FLAG_TIP, { node: { flagged: true, flag_source: "direct" } }, null);
    const legacy = wb.element.querySelector<HTMLButtonElement>("[data-action='clear-flag']")!;
    assert.equal(legacy.disabled, false);
    legacy.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    assert.equal(legacy.disabled, true);
    assert.deepEqual(calls.at(-1), { method: "action", args: ["clear-flag", FLAG_TIP] });
    wb.actionAck("clear-flag", FLAG_TIP, false, "daemon unreachable");
    assert.ok(wb.element.textContent!.includes("daemon unreachable"));
  });

  it("pairs the workbench's dual flag with the token on the clicked button", () => {
    const { wb, calls } = setup();
    const payload = fixturePayload(fixture);
    const raw = payload.nodes.find((node) => node.label === FLAG_TIP)!;
    Object.assign(raw, { flag_inherited_from: LOCKED });
    const next = buildScene(payload).scene;
    wb.applyScene(next, deriveSets(next));
    wb.showNode(FLAG_TIP);
    assert.deepEqual(next.nodes.get(FLAG_TIP)?.flagInheritedFrom, LOCKED);
    assert.ok(wb.element.querySelector(`.wb-flag [data-nav="${LOCKED}"]`));
    assert.match(wb.element.querySelector(".wb-chips")!.textContent!, /⚑ flagged.*⚑ inherited/);
    wb.applyDetail(FLAG_TIP, { flag_token: "painted" }, null);
    assert.ok(wb.element.querySelector('[data-action="flag"]'));
    const painted = wb.element.querySelector<HTMLButtonElement>('[data-action="clear-flag"]')!;
    wb.applyDetail(FLAG_TIP, { node: { ...raw, flag_reason: "Replacement" }, flag_token: "replacement" }, null);
    painted.click();
    assert.deepEqual(calls.at(-1), { method: "action", args: ["clear-flag", FLAG_TIP, "painted"] });
  });

  it("keeps a legacy clear in flight across context repaints and navigation", () => {
    const { wb, calls } = setup();
    const clear = () => wb.element.querySelector<HTMLButtonElement>('[data-action="clear-flag"]')!;
    const show = () => {
      wb.showNode(FLAG_TIP);
      wb.applyDetail(FLAG_TIP, { node: { flagged: true, flag_source: "direct" } }, null);
    };
    show();
    clear().click();
    wb.applyContext(FLAG_TIP, {});
    assert.equal(clear().disabled, true);
    clear().click();
    wb.showNode(LOCKED);
    show();
    clear().click();
    assert.equal(calls.filter(({ method }) => method === "action").length, 1);
    wb.showNode(LOCKED);
    wb.actionAck("clear-flag", FLAG_TIP, false);
    show();
    assert.equal(clear().disabled, false);
  });

  it("hides judgments for the former concern while paired publications request replacement detail", () => {
    for (const contextFirst of [true, false]) {
      const { wb, calls } = setup();
      wb.showNode(FLAG_TIP);
      wb.applyDetail(FLAG_TIP, {
        node: { flagged: true, flag_source: "direct", flag_reason: "OLD" },
        flag_token: "old",
        active_flag_judgment: { verdict: "WARNING" },
        clear_suggestion_judgment: { verdict: "NOISSUE", feedback: "OLD passed" },
      }, null);
      assert.equal(wb.element.querySelector("[data-clear-feedback]")?.textContent, "OLD passed");
      const payload = fixturePayload(fixture);
      Object.assign(payload.nodes.find((node) => node.label === FLAG_TIP)!, { flag_reason: "NEW" });
      const next = buildScene(payload).scene;
      const applyContext = () => wb.refreshFromGraphContext(payload.nodes);
      const applyScene = () => wb.applyScene(next, deriveSets(next));
      calls.length = 0;
      if (contextFirst) {
        applyContext();
        applyScene();
      } else {
        applyScene();
        applyContext();
      }
      assert.equal(wb.element.querySelector("[data-flag-reason]")?.textContent, "NEW");
      assert.equal(wb.element.querySelector("[data-clear-feedback]"), null);
      assert.doesNotMatch(wb.element.querySelector(".wb-flag")!.textContent!, /review judgment|WARNING/);
      assert.equal(wb.element.querySelector<HTMLButtonElement>('[data-action="clear-flag"]')!.disabled, true);
      assert.deepEqual(calls.filter(({ method }) => method === "fetchNode"),
        [{ method: "fetchNode", args: [FLAG_TIP] }]);
    }
  });

  it("title click hands the raw label to the host clipboard", () => {
    const { wb, calls, dom } = setup();
    wb.showNode(FLAG_TIP);
    const title = wb.element.querySelector<HTMLElement>(".wb-title[data-copy]")!;
    assert.equal(title.dataset.copy, FLAG_TIP);
    title.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    assert.deepEqual(calls.at(-1), { method: "copy", args: [FLAG_TIP] });
    assert.equal(wb.isOpen(), true);
  });

  it("pops out to the full inspector and closes the drawer — one open view per node", () => {
    const { wb, calls, dom } = setup();
    wb.showNode(FLAG_TIP);
    wb.element
      .querySelector<HTMLElement>("[data-inspector]")!
      .dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    assert.deepEqual(
      calls.filter((c) => c.method === "openInspector" || c.method === "closed"),
      [
        { method: "openInspector", args: [FLAG_TIP] },
        { method: "closed", args: [] },
      ],
    );
    assert.equal(wb.isOpen(), false);
  });

  // The host resolves the umbrella setting before sending workflow_settings,
  // so these buttons state what is in force; the click still writes the leaf
  // each one names, which the host reads fresh from settings.
  function showLevers(
    wb: ReturnType<typeof setup>["wb"],
    workflow_settings: Record<string, boolean>,
  ): string[] {
    wb.applyDetail(FLAG_TIP, { node: { label: FLAG_TIP }, workflow_settings }, null);
    return [...wb.element.querySelectorAll("[data-action^='toggle-']")].map(
      (b) => b.textContent!,
    );
  }

  it("labels each repair lever with the leaf its own click flips", () => {
    const { wb } = setup();
    wb.showNode(FLAG_TIP);
    assert.deepEqual(
      showLevers(wb, {
        flag_repair_mode: true,
        auto_node_edits: true,
        auto_flag_clearing: true,
      }),
      ["flag repair mode: on", "agent node edits: on", "agent flag-clearing: on"],
    );
    assert.deepEqual(
      showLevers(wb, {
        flag_repair_mode: false,
        auto_node_edits: false,
        auto_flag_clearing: false,
      }),
      ["flag repair mode: off", "agent node edits: off", "agent flag-clearing: off"],
    );
  });

  it("marks a lever the umbrella is overriding instead of reading it as set", () => {
    const { wb } = setup();
    wb.showNode(FLAG_TIP);
    // The permission is in force, but neither autonomy leaf is stored on.
    // Reading these as a bare "on" would claim the leaf is set and leave a
    // click with nothing visible to change.
    assert.deepEqual(
      showLevers(wb, {
        flag_repair_mode: false,
        auto_node_edits: false,
        auto_flag_clearing: false,
        full_auto: true,
      }),
      [
        "flag repair mode: off",
        "agent node edits: off (full auto)",
        "agent flag-clearing: off (full auto)",
      ],
    );
    // A leaf that is genuinely set needs no marker: the click turns it off.
    assert.deepEqual(
      showLevers(wb, {
        flag_repair_mode: false,
        auto_node_edits: true,
        auto_flag_clearing: false,
        full_auto: true,
      }),
      [
        "flag repair mode: off",
        "agent node edits: on",
        "agent flag-clearing: off (full auto)",
      ],
    );
  });

  it("leaves the flag-repair lever alone under full auto", () => {
    // `flag_repair_mode` is outside the umbrella, so full auto grants it
    // nothing. One `overridden` value applied to every lever — which is how
    // this rendered before the three-leaf split — would have it claiming a
    // permission full auto does not confer.
    const { wb } = setup();
    wb.showNode(FLAG_TIP);
    const levers = showLevers(wb, {
      flag_repair_mode: false,
      auto_node_edits: false,
      auto_flag_clearing: false,
      full_auto: true,
    });
    assert.equal(levers[0], "flag repair mode: off");
    const title = wb.element
      .querySelector("[data-action='toggle-flag-repair']")!
      .getAttribute("title")!;
    assert.ok(!title.includes("Full auto is granting this now"));
    assert.ok(
      wb.element
        .querySelector("[data-action='toggle-auto-node-edits']")!
        .getAttribute("title")!
        .includes("Full auto is granting this now"),
      "the leaf the umbrella does cover still says so",
    );
  });

  it("says on the agent-node-edits lever what it lets an agent delete", () => {
    const { wb } = setup();
    wb.showNode(FLAG_TIP);
    showLevers(wb, { flag_repair_mode: false, auto_node_edits: false, auto_flag_clearing: false });
    const title = wb.element
      .querySelector("[data-action='toggle-auto-node-edits']")!
      .getAttribute("title")!;
    assert.ok(
      title.includes(
        "A repair delete removes the dependency from each dependent and adds an own flag to direct stable dependents that lack one.",
      ),
      title,
    );
  });

  it("keeps an overridden lever's click honest: it writes, and the label moves", () => {
    const { wb, calls } = setup();
    wb.showNode(FLAG_TIP);
    showLevers(wb, {
      flag_repair_mode: false,
      auto_node_edits: false,
      auto_flag_clearing: false,
      full_auto: true,
    });

    const button = wb.element.querySelector<HTMLButtonElement>(
      "[data-action='toggle-auto-node-edits']",
    )!;
    assert.equal(button.textContent, "agent node edits: off (full auto)");
    button.click();
    assert.deepEqual(
      calls.filter((call) => call.method === "action"),
      [{ method: "action", args: ["toggle-auto-node-edits", FLAG_TIP] }],
      "the click still asks the host to flip the leaf",
    );

    // The host writes the leaf and re-sends; the label has to have moved, or
    // the write just happened invisibly.
    const after = showLevers(wb, {
      flag_repair_mode: false,
      auto_node_edits: true,
      auto_flag_clearing: false,
      full_auto: true,
    });
    assert.equal(after[1], "agent node edits: on");
    assert.notEqual(after[1], "agent node edits: off (full auto)");
  });

  it("renders inline markdown in the statement and ships the code-span rule", () => {
    const { wb, dom } = setup();
    wb.showNode(FLAG_TIP);
    wb.applyDetail(
      FLAG_TIP,
      { node: { label: FLAG_TIP, content: "run `op sync` on $K_3$ **now**" } },
      null,
    );
    const statement = wb.element.querySelector("[data-statement]")!;
    assert.equal(statement.querySelector("code.md-code")!.textContent, "op sync");
    assert.equal(statement.querySelector("strong")!.textContent, "now");
    assert.ok(statement.textContent!.includes("[tex:K_3]"));
    const style = dom.window.document.querySelector("style")!;
    assert.ok(style.textContent!.includes(".md-code {"), "the drawer styles what tex.ts emits");
  });
});

describe("workbench region mode", () => {
  it("shows the member ledger with click-through navigation and no actions", () => {
    const { wb, calls, dom } = setup();
    const region = scene.regions.find((r) => r.kind === "cluster")!;
    wb.showRegion(region);
    assert.ok(wb.element.textContent!.includes(`${region.members.length} members`));
    const members = wb.element.querySelectorAll<HTMLElement>(".wb-member");
    assert.equal(members.length, region.members.length);
    assert.equal(wb.element.querySelectorAll("[data-action]").length, 0);
    assert.equal(wb.element.querySelectorAll("[data-dashboard]").length, 0, "clusters have no dashboard card");
    members[0].dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    assert.deepEqual(calls.at(-1), { method: "navigate", args: [region.members[0]] });
  });

  it("member rows light their node in the graph while hovered", () => {
    const { wb, calls, dom } = setup();
    const region = scene.regions.find((r) => r.kind === "target")!;
    wb.showRegion(region);
    const row = wb.element.querySelector<HTMLElement>(".wb-member")!;
    row.dispatchEvent(new dom.window.MouseEvent("mouseenter"));
    row.dispatchEvent(new dom.window.MouseEvent("mouseleave"));
    const highlights = calls.filter((c) => c.method === "highlight").map((c) => c.args[0]);
    assert.deepEqual(highlights, [region.members[0], null]);
  });

  it("target regions show deliverables and deep-link to their dashboard card", () => {
    const { wb, calls, dom } = setup();
    const region = scene.regions.find((r) => r.kind === "target")!;
    wb.showRegion(region);
    assert.ok(region.deliverables.length > 0, "fixture targets carry deliverables");
    for (const d of region.deliverables) {
      assert.ok(wb.element.textContent!.includes(d), d);
    }
    assert.ok(wb.element.textContent!.includes(`${region.stageCount} Stage`));
    const button = wb.element.querySelector<HTMLElement>("[data-dashboard]")!;
    button.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    assert.deepEqual(calls.at(-1), { method: "openTarget", args: [region.id] });
  });

  it("close empties the drawer and reports to the host", () => {
    const { wb, calls, dom } = setup();
    wb.showNode(FLAG_TIP);
    wb.element
      .querySelector<HTMLElement>(".wb-close")!
      .dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    assert.equal(wb.isOpen(), false);
    assert.ok(calls.some((c) => c.method === "closed"));
  });
});

describe("workbench Stage mode", () => {
  const stageRecord = (): SceneStage => ({
    ...scene.hierarchy.stages[0],
    id: "draft:FINITE_DUALITY_ROTATION",
    presentationId: "draft:FINITE_DUALITY_ROTATION",
    title: "Finite duality rotation",
    state: "resolved",
    memberLabels: [...scene.nodes.keys()].slice(0, 2),
    prenodeLabel: "draft:FINITE_DUALITY_ROTATION",
    description: "Establish the finite duality rotation.",
    contentPreview: "$F \\mapsto F \\cos \\theta + {{}^\\star F} \\sin \\theta$",
  });

  it("resolves an explicit draft handle to its Stage without replacing the drawer", () => {
    const { wb, calls, dom } = setup();
    const stage = stageRecord();
    wb.applyScene({ ...scene, hierarchy: { ...scene.hierarchy, stages: [stage] } }, sets);
    wb.showStage(stage);
    wb.applyDetail(stage.prenodeLabel!, {
      content: `[source Stage](${stage.prenodeLabel})`,
    }, null);
    const anchor = wb.element.querySelector<HTMLAnchorElement>("[data-stage-statement] a")!;
    assert.equal(anchor.textContent, "source Stage");
    anchor.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true, cancelable: true }));
    assert.deepEqual(calls.filter((call) => call.method === "reveal"), [
      { method: "reveal", args: [stage.prenodeLabel] },
    ]);
    assert.equal(wb.currentLabel(), stage.prenodeLabel);
  });

  it("opens the originating prenode with a product ledger and full-detail fetch", () => {
    const { wb, calls } = setup();
    const stage = stageRecord();
    wb.showStage(stage);

    assert.equal(wb.currentLabel(), stage.prenodeLabel);
    assert.ok(wb.element.textContent!.includes("Finite duality rotation"));
    assert.ok(wb.element.textContent!.includes("prenode"));
    assert.ok(wb.element.textContent!.includes(`${stage.memberLabels.length} members`));
    assert.equal(wb.element.querySelectorAll(".wb-member").length, stage.memberLabels.length);
    assert.deepEqual(calls.filter((call) => call.method === "fetchNode"), [
      { method: "fetchNode", args: [stage.prenodeLabel] },
    ]);
    assert.equal(calls.some((call) => call.method === "fetchContext"), false);

    wb.applyDetail(stage.prenodeLabel!, {
      draft_handle: stage.prenodeLabel!,
      content: "$e^{\\theta \\star}F$",
    }, null);
    assert.ok(wb.element.querySelector("[data-stage-statement]")!.textContent!.includes("[tex:e^{\\theta \\star}F]"));
  });

  it("hands the exact prenode to the inspector and keeps loose batches semantic", () => {
    const { wb, calls, dom } = setup();
    const stage = stageRecord();
    wb.showStage(stage);
    wb.element
      .querySelector<HTMLElement>("[data-stage-inspector]")!
      .dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    assert.deepEqual(
      calls.filter((call) => call.method === "openInspector" || call.method === "closed"),
      [
        { method: "openInspector", args: [stage.prenodeLabel] },
        { method: "closed", args: [] },
      ],
    );

    const loose: SceneStage = {
      ...stage,
      id: "loose:v1:goal:none:member",
      title: "Unstaged work",
      prenodeLabel: null,
    };
    const fetchesBefore = calls.filter((call) => call.method === "fetchNode").length;
    wb.showStage(loose);
    assert.ok(wb.element.textContent!.includes("unstaged batch"));
    assert.equal(wb.element.querySelector("[data-stage-inspector]"), null);
    assert.equal(calls.filter((call) => call.method === "fetchNode").length, fetchesBefore);
  });

  it("says nothing about staleness on a Stage whose products are where it says", () => {
    const { wb } = setup();
    wb.showStage(stageRecord());
    assert.equal(wb.element.querySelector(".wb-flag.stale"), null);
    assert.ok(!wb.element.textContent!.includes("out of date"));
  });

  it("names each stale product and how it went, without inlining any diff", () => {
    const { wb } = setup();
    const moved = [...scene.nodes.keys()][0];
    wb.showStage({
      ...stageRecord(),
      stale: true,
      staleProducts: [
        { uid: "node-moved", label: moved, label_snapshot: moved, reason: "moved" },
        { uid: "node-gone", label: null, label_snapshot: "SINCE_DELETED_LEMMA", reason: "vanished" },
      ],
    });

    const box = wb.element.querySelector(".wb-flag.stale")!;
    assert.ok(box, "the stale Stage carries its own box");
    assert.ok(box.textContent!.includes("out of date"));
    assert.ok(box.textContent!.includes("changed or added since curation"));
    assert.ok(box.textContent!.includes("no longer in the graph"));
    assert.ok(
      wb.element.textContent!.includes("⧗ out of date"),
      "and a chip in the header strip",
    );
    // The moved product still exists, so it navigates; the vanished one has no
    // live node and stays plain text.
    const links = [...box.querySelectorAll<HTMLElement>("[data-nav]")].map((el) => el.dataset.nav);
    assert.deepEqual(links, [moved]);
    assert.equal(box.querySelector("pre"), null, "no diff is inlined here");
  });

  it("navigates from a moved stale product", () => {
    const { wb, calls, dom } = setup();
    const moved = [...scene.nodes.keys()][0];
    wb.showStage({
      ...stageRecord(),
      stale: true,
      staleProducts: [{ uid: "node-moved", label: moved, label_snapshot: moved, reason: "moved" }],
    });
    wb.element
      .querySelector<HTMLElement>(".wb-flag.stale [data-nav]")!
      .dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));

    assert.deepEqual(calls.filter((call) => call.method === "navigate"), [
      { method: "navigate", args: [moved] },
    ]);
  });

  it("the dependency, Supports, region and Stage rows give the member and inherited source their own buttons", () => {
    const { wb, calls } = setup();
    const payload = fixturePayload(fixture);
    const focus = scene.nodes.get(FLAG_TIP)!;
    const upstream = focus.deps[0];
    const downstream = focus.dependents[0];
    assert.ok(upstream && downstream);
    for (const raw of payload.nodes.filter((node) => node.label === upstream || node.label === downstream)) {
      Object.assign(raw, { flagged: true, flag_source: "direct", flag_inherited_from: LOCKED });
    }
    const next = buildScene(payload).scene;
    wb.applyScene(next, deriveSets(next));
    const check = (scope: Element, label: string) => {
      const member = scope.querySelector<HTMLButtonElement>(`button[data-nav="${label}"]`)!;
      const source = scope.querySelector<HTMLButtonElement>(`button[data-nav="${LOCKED}"]`)!;
      assert.equal(member.tabIndex, 0);
      assert.equal(source.tabIndex, 0);
      assert.match(scope.textContent!, /⚑ flagged.*⚑ inherited from/);
      calls.length = 0;
      member.click();
      source.click();
      assert.deepEqual(calls.filter(({ method }) => method === "navigate"), [
        { method: "navigate", args: [label] },
        { method: "navigate", args: [LOCKED] },
      ]);
    };
    wb.showNode(FLAG_TIP);
    check(wb.element.querySelector(`.wb-card[data-nav="${upstream}"]`)!, upstream);
    check(wb.element.querySelector(`.wb-dep-chips [data-nav="${downstream}"]`)!, downstream);
    wb.showRegion({ ...next.regions[0], members: [upstream] });
    check(wb.element.querySelector(".wb-member")!, upstream);
    wb.showStage({ ...stageRecord(), memberLabels: [upstream], stale: true, staleProducts: [
      { uid: "moved", label: upstream, label_snapshot: upstream, reason: "moved" },
    ] });
    check(wb.element.querySelector(".wb-member")!, upstream);
    check(wb.element.querySelector(".wb-flag.stale .wb-flag-row")!, upstream);
  });

  it("names and addresses a renamed product by its current label", () => {
    const { wb, calls, dom } = setup();
    const current = [...scene.nodes.keys()][0];
    wb.showStage({
      ...stageRecord(),
      stale: true,
      staleProducts: [
        { uid: "node-moved", label: current, label_snapshot: "RECORDED_NAME", reason: "moved" },
      ],
    });

    const box = wb.element.querySelector(".wb-flag.stale")!;
    const chip = box.querySelector<HTMLElement>("[data-nav]")!;
    assert.equal(chip.dataset.nav, current);
    assert.equal(chip.textContent, humanizeLabel(current));
    assert.ok(!box.textContent!.includes(humanizeLabel("RECORDED_NAME")));
    chip.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    assert.deepEqual(calls.filter((call) => call.method === "navigate"), [
      { method: "navigate", args: [current] },
    ]);
  });

  it("names a deleted product, and an entry with no current label, by the recorded label without a link", () => {
    const { wb } = setup();
    wb.showStage({
      ...stageRecord(),
      stale: true,
      staleProducts: [
        { uid: "node-gone", label: null, label_snapshot: "SINCE_DELETED_LEMMA", reason: "vanished" },
        { label_snapshot: "FROM_AN_OLDER_ENGINE", reason: "moved" },
      ],
    });

    const box = wb.element.querySelector(".wb-flag.stale")!;
    const rows = [...box.querySelectorAll(".wb-flag-row")].map((row) => row.textContent);
    assert.deepEqual(rows, [
      `${humanizeLabel("SINCE_DELETED_LEMMA")} — no longer in the graph`,
      `${humanizeLabel("FROM_AN_OLDER_ENGINE")} changed or added since curation`,
    ]);
    assert.equal(box.querySelector("[data-nav]"), null);
  });

  it("heads the stale box for products changed or added", () => {
    const { wb } = setup();
    wb.showStage({
      ...stageRecord(),
      stale: true,
      staleProducts: [{ uid: "node-new", label: "JOINED", label_snapshot: "JOINED", reason: "moved" }],
    });
    assert.ok(
      wb.element.querySelector(".wb-flag.stale")!.textContent!.includes(
        "products changed or were added after this narrative was written",
      ),
    );
  });

  it("links a Stage's pending proposals to the diff panel", () => {
    const { wb, calls, dom } = setup();
    wb.showStage({ ...stageRecord(), pendingProposals: [8, 9] });

    const box = wb.element.querySelector(".wb-flag.propose")!;
    assert.ok(box, "the Stage carries its proposal block");
    assert.ok(box.textContent!.includes("2 proposed edits"));
    assert.ok(box.textContent!.includes("nothing is written until you accept"));
    box
      .querySelector<HTMLElement>("[data-proposal]")!
      .dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));

    assert.deepEqual(calls.filter((call) => call.method === "openProposal"), [
      { method: "openProposal", args: [8] },
    ]);
  });
});

describe("workbench proposal block", () => {
  const PROPOSED = [...scene.nodes.keys()].find((label) => label !== FLAG_TIP)!;

  /** The scene with proposals hung on one node, so the drawer has something to
   *  render without reaching for a second fixture. */
  function sceneWithProposals(label: string, ids: number[]) {
    const nodes = new Map(scene.nodes);
    nodes.set(label, { ...nodes.get(label)!, pendingProposals: ids });
    return { ...scene, nodes };
  }

  it("stays silent on a node with no proposals", () => {
    const { wb } = setup();
    wb.showNode(PROPOSED);
    assert.equal(wb.element.querySelector(".wb-flag.propose"), null);
  });

  it("names the count, chips it, and links out — never inlining the diff", () => {
    const { wb, calls, dom } = setup();
    wb.applyScene(sceneWithProposals(PROPOSED, [12]), sets);
    wb.showNode(PROPOSED);

    assert.ok(wb.element.textContent!.includes("1 proposed"), "the chip strip counts them");
    const box = wb.element.querySelector(".wb-flag.propose")!;
    assert.ok(box.textContent!.includes("1 proposed edit"));
    assert.equal(box.querySelector("pre"), null, "no diff is inlined here");

    box
      .querySelector<HTMLElement>("[data-proposal]")!
      .dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    assert.deepEqual(calls.filter((call) => call.method === "openProposal"), [
      { method: "openProposal", args: [12] },
    ]);
  });

  it("shows the flag block and the proposal block together on a node carrying both", () => {
    const { wb } = setup();
    wb.applyScene(sceneWithProposals(FLAG_TIP, [5]), sets);
    wb.showNode(FLAG_TIP);

    assert.ok(wb.element.querySelector(".wb-flag:not(.propose)"), "the flag block stands");
    assert.ok(wb.element.querySelector(".wb-flag.propose"), "and so does the proposal block");
  });
});

describe("workbench prose surfaces", () => {
  /** A workbench whose scene carries one patched node, so a description can
   *  hold math without mutating the shared fixture scene. */
  function withNode(label: string, patch: Record<string, unknown>) {
    const harness = setup();
    const nodes = new Map(scene.nodes);
    nodes.set(label, { ...nodes.get(label)!, ...patch } as never);
    harness.wb.applyScene({ ...scene, nodes } as never, sets);
    return harness;
  }

  it("reveals an explicit graph reference without replacing the passage or scroll", () => {
    const { wb, calls, dom } = setup();
    wb.showNode(FLAG_TIP);
    wb.applyDetail(FLAG_TIP, {
      node: { label: FLAG_TIP, content: `[stable result](node:${LOCKED}) and [missing](node:UNKNOWN)` },
    }, null);
    const body = wb.element.querySelector<HTMLElement>(".wb-body")!;
    body.scrollTop = 42;
    const statement = wb.element.querySelector<HTMLElement>("[data-statement]")!;
    const anchor = statement.querySelector<HTMLAnchorElement>(`a[href="node:${LOCKED}"]`)!;
    assert.equal(anchor.textContent, "stable result");
    assert.equal(statement.querySelectorAll("a").length, 1);
    anchor.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true, cancelable: true }));
    assert.deepEqual(calls.filter((call) => call.method === "reveal"), [
      { method: "reveal", args: [LOCKED] },
    ]);
    assert.equal(wb.currentLabel(), FLAG_TIP);
    assert.equal(body.scrollTop, 42);
  });

  it("renders a node's description and leaves markup in it literal", () => {
    const { wb } = withNode(FLAG_TIP, { description: "the $c_0$ sector, <b>not bold</b>" });
    wb.showNode(FLAG_TIP);
    const body = wb.element.querySelector("[data-node-description]")!;
    assert.ok(body.textContent!.includes("[tex:c_0]"), body.textContent!);
    assert.equal(body.querySelector("b"), null);
    assert.ok(body.textContent!.includes("<b>not bold</b>"));
  });

  it("opens a literature reference without replacing the passage or scroll", () => {
    const { wb, calls } = setup();
    wb.setLiterature(["Sahoo:2018lxl"]);
    wb.showNode(FLAG_TIP);
    wb.applyDetail(FLAG_TIP, {
      node: { label: FLAG_TIP, content: "Read [Sahoo 2018](Sahoo:2018lxl)." },
    }, null);
    const body = wb.element.querySelector<HTMLElement>(".wb-body")!;
    body.scrollTop = 42;
    wb.element.querySelector<HTMLAnchorElement>("a[data-op-literature]")!.click();
    assert.deepEqual(calls.filter((call) => call.method === "openLiterature"), [
      { method: "openLiterature", args: ["Sahoo:2018lxl"] },
    ]);
    assert.equal(wb.currentLabel(), FLAG_TIP);
    assert.equal(body.scrollTop, 42);
  });

  it("resolves literature in region summaries before any node has been opened", () => {
    const { wb, calls } = setup();
    wb.setLiterature(["Sahoo:2018lxl"]);
    wb.showRegion({ ...scene.regions[0], summary: "See [Sahoo 2018](Sahoo:2018lxl)." });
    wb.element.querySelector<HTMLAnchorElement>("a[data-op-literature]")!.click();
    assert.equal(calls.at(-1)?.method, "openLiterature");
  });

  it("renders the clear-suggestion feedback", () => {
    const { wb } = setup();
    wb.showNode(FLAG_TIP);
    wb.applyDetail(
      FLAG_TIP,
      {
        node: { label: FLAG_TIP },
        clear_suggestion_judgment: { verdict: "MINOR", feedback: "the $c_0$ term is fine", role_set: "critic" },
      } as never,
      null,
    );
    const box = wb.element.querySelector(".wb-flag.ok")!;
    assert.ok(box.textContent!.includes("[tex:c_0]"), box.textContent!);
  });

  // The judge/flag tool descriptions tell agents to separate technical detail
  // with blank lines. The reader retains that separation as paragraphs.
  it("keeps paragraph breaks in multi-line clear-suggestion feedback", () => {
    const { wb, dom } = setup();
    wb.showNode(FLAG_TIP);
    wb.applyDetail(
      FLAG_TIP,
      {
        node: { label: FLAG_TIP },
        clear_suggestion_judgment: {
          verdict: "MINOR",
          feedback: "The sign is fine.\n\nThe $c_0$ term was already normalized upstream.",
          role_set: "critic",
        },
      } as never,
      null,
    );
    const feedback = wb.element.querySelector<HTMLElement>("[data-clear-feedback]")!;
    assert.equal(feedback.querySelectorAll("p").length, 2);
    assert.equal(dom.window.getComputedStyle(feedback).whiteSpace, "pre-line");
    // Same rule as the flag reason it sits beside; neither collapses.
    const reason = wb.element.querySelector<HTMLElement>("[data-flag-reason]")!;
    assert.equal(dom.window.getComputedStyle(reason).whiteSpace, "pre-line");
  });

  it("renders the upstream assumptions", () => {
    const { wb } = setup();
    wb.showNode(FLAG_TIP);
    wb.applyContext(FLAG_TIP, {
      cumulative_variables: {},
      cumulative_assumptions: { "central charge $c > 1$": ["UPSTREAM_A"] },
      shadowing_warnings: [],
    });
    const scope = wb.element.querySelector(".wb-scope")!;
    assert.ok(scope.textContent!.includes("[tex:c > 1]"), scope.textContent!);
  });

  it("renders the scope strip's variables, a lone dollar sign left literal", () => {
    const { wb } = setup();
    wb.showNode(FLAG_TIP);
    wb.applyDetail(
      FLAG_TIP,
      { node: { label: FLAG_TIP, variables_introduced: ["$K_3$"], variables_used: ["$c_0$", "c$1"] } },
      null,
    );
    wb.applyContext(FLAG_TIP, {
      cumulative_variables: { "$L_n$": ["UPSTREAM_A"] },
      cumulative_assumptions: {},
      shadowing_warnings: [],
    });
    const scope = wb.element.querySelector(".wb-scope")!.textContent!;
    assert.ok(scope.includes("introduces [tex:K_3]"), scope);
    assert.ok(scope.includes("uses [tex:c_0], c$1"), scope);
    assert.ok(scope.includes("in scope [tex:L_n]"), scope);
  });

  it("renders a region's summary and its deliverables", () => {
    const { wb } = setup();
    const region = scene.regions.find((r) => r.kind === "target")!;
    wb.showRegion({
      ...region,
      summary: "the $\\Lambda$ sector",
      deliverables: ["a bound on $\\epsilon$", "<b>not bold</b>"],
    });
    assert.ok(wb.element.querySelector("[data-region-summary]")!.textContent!.includes("[tex:\\Lambda]"));
    const cells = [...wb.element.querySelectorAll("[data-deliverable]")];
    assert.ok(cells[0].textContent!.includes("[tex:\\epsilon]"));
    assert.equal(cells[1].querySelector("b"), null);
    assert.equal(cells[1].textContent, "<b>not bold</b>");
  });

  it("renders a Stage's description", () => {
    const { wb } = setup();
    wb.showStage({
      ...scene.hierarchy.stages[0],
      id: "draft:D",
      presentationId: "draft:D",
      title: "Duality",
      state: "resolved",
      memberLabels: [],
      prenodeLabel: "draft:D",
      description: "rotate by $\\theta$",
      contentPreview: "",
    } as SceneStage);
    assert.ok(
      wb.element.querySelector("[data-stage-description]")!.textContent!.includes("[tex:\\theta]"),
    );
  });

  it("reads a loaded statement strictly and a truncated preview tolerantly", () => {
    const { wb } = withNode(FLAG_TIP, { contentPreview: "cut mid-span $E = mc" });
    wb.showNode(FLAG_TIP);
    // The preview is a 460-char cut, so an orphaned opener still renders.
    assert.ok(
      wb.element.querySelector("[data-statement]")!.textContent!.includes("[tex:E = mc]"),
      wb.element.querySelector("[data-statement]")!.textContent!,
    );
    // The loaded value is whole: a lone `$` in it is prose, and stays literal.
    wb.applyDetail(FLAG_TIP, { node: { label: FLAG_TIP, content: "costs $5 to run" } }, null);
    const statement = wb.element.querySelector("[data-statement]")!;
    assert.equal(statement.querySelector(".op-sf-view")!.textContent, "costs $5 to run");
  });
});


describe("reader refreshes that repeat what is on screen", () => {
  const prenode: GraphPayloadNode = { label: "RAW_PLAN", draft_handle: "draft:PLAN", status: "prenode" };
  const target: TargetPayload = { id: "goal-1", label: "Goal One", state: "active" };
  const detail = (content = "Before") => ({ node: { label: FLAG_TIP, content, description: "Description" } });
  const levers = { flag_repair_mode: false, auto_node_edits: false, auto_flag_clearing: false, full_auto: false };

  it("leaves the passage standing through repeated literature, drafts, targets and detail", () => {
    const { wb } = setup();
    wb.setLiterature(["Sahoo:2018lxl"]);
    wb.applyDrafts([prenode], [target]);
    wb.showNode(FLAG_TIP);
    wb.applyDetail(FLAG_TIP, detail(), null);
    const body = wb.element.querySelector<HTMLElement>(".wb-body")!;
    const paragraph = wb.element.querySelector<HTMLElement>("[data-statement] p")!;
    assert.ok(paragraph);
    body.scrollTop = 42;

    // One host refresh: the same payloads, freshly parsed.
    wb.setLiterature(["Sahoo:2018lxl"]);
    wb.applyDrafts([{ ...prenode }], [{ ...target }]);
    wb.applyDetail(FLAG_TIP, detail(), null);
    assert.equal(wb.element.querySelector(".wb-body"), body);
    assert.equal(wb.element.querySelector("[data-statement] p"), paragraph);
    assert.equal(body.scrollTop, 42);

    wb.applyDetail(FLAG_TIP, detail("After"), null);
    const redrawn = wb.element.querySelector<HTMLElement>(".wb-body")!;
    assert.notEqual(redrawn, body);
    assert.ok(wb.element.querySelector("[data-statement]")!.textContent!.includes("After"));

    wb.applyDrafts([{ ...prenode, description: "Refreshed" }], [target]);
    assert.notEqual(wb.element.querySelector(".wb-body"), redrawn);

    // A republished scene redraws once, and the repeats after it are skipped.
    wb.applyScene({ ...scene }, sets);
    const afterScene = wb.element.querySelector(".wb-body");
    wb.applyDrafts([{ ...prenode, description: "Refreshed" }], [target]);
    wb.applyDetail(FLAG_TIP, detail("After"), null);
    assert.equal(wb.element.querySelector(".wb-body"), afterScene);
  });

  it("leaves a Goal, a Stage and an uncurated passage standing through a repeat", () => {
    const { wb } = setup();
    wb.applyDrafts([prenode], [target]);
    const repeat = (): void => wb.applyDrafts([{ ...prenode }], [{ ...target }]);

    wb.showRegion(scene.regions[0]);
    const goal = wb.element.querySelector(".wb-body");
    repeat();
    assert.equal(wb.element.querySelector(".wb-body"), goal);

    wb.showStage(scene.hierarchy.stages[0]);
    const stage = wb.element.querySelector(".wb-body");
    repeat();
    assert.equal(wb.element.querySelector(".wb-body"), stage);

    wb.showDraft("draft:PLAN");
    wb.applyDetail(prenode.label, { node: { content: "Before" } }, null);
    const uncurated = wb.element.querySelector(".wb-body");
    repeat();
    wb.applyDetail(prenode.label, { node: { content: "Before" } }, null);
    assert.equal(wb.element.querySelector(".wb-body"), uncurated);
  });

  it("hands a field the text it refused while open in the editor, on the next repeat", () => {
    const { wb } = setup();
    wb.showNode(FLAG_TIP);
    wb.applyDetail(FLAG_TIP, detail("Before"), null);
    wb.element.querySelector<HTMLElement>("[data-statement] .op-sf-view")!.click();
    const editor = wb.element.querySelector<HTMLTextAreaElement>("[data-statement] textarea")!;

    // An agent's edit arrives while the editor is open and untouched.
    wb.applyDetail(FLAG_TIP, detail("After"), null);
    assert.equal(editor.value, "Before");
    editor.blur();
    assert.ok(wb.element.querySelector("[data-statement] .op-sf-view")!.textContent!.includes("Before"));

    const body = wb.element.querySelector(".wb-body");
    wb.applyDetail(FLAG_TIP, detail("After"), null);
    assert.ok(wb.element.querySelector("[data-statement] .op-sf-view")!.textContent!.includes("After"));
    assert.equal(wb.element.querySelector(".wb-body"), body);
  });

  it("takes the drafts in full once after a scene application that ended early", () => {
    const { wb } = setup(false);
    const resolved: GraphPayloadNode = { ...prenode, draft_resolution_state: "resolved" };
    wb.applyDrafts([resolved], []);
    wb.showDraft("draft:PLAN");
    // The Stage arrives: the scene application promotes the draft and returns
    // before it refreshes the reader's Goal and cluster visits.
    const stage = { ...scene.hierarchy.stages[0], presentationId: "draft:PLAN", prenodeLabel: resolved.label };
    wb.applyScene({ ...scene, hierarchy: { ...scene.hierarchy, stages: [stage] } }, sets);
    const promoted = wb.element.querySelector(".wb-body");

    wb.applyDrafts([{ ...resolved }], []);
    const settled = wb.element.querySelector(".wb-body");
    assert.notEqual(settled, promoted);
    wb.applyDrafts([{ ...resolved }], []);
    assert.equal(wb.element.querySelector(".wb-body"), settled);
  });

  it("takes an update again after it threw", () => {
    const { wb } = setup();
    wb.showNode(FLAG_TIP);
    const malformedDrafts = [null] as unknown as GraphPayloadNode[];
    assert.throws(() => wb.applyDrafts(malformedDrafts, []));
    assert.throws(() => wb.applyDrafts(malformedDrafts, []));

    const malformedDetail = { node: { label: FLAG_TIP, variables_introduced: { length: 1 } } };
    assert.throws(() => wb.applyDetail(FLAG_TIP, malformedDetail, null));
    assert.throws(() => wb.applyDetail(FLAG_TIP, malformedDetail, null));
  });

  it("redraws on a repeat while an action button waits to be re-enabled", () => {
    const { wb } = setup();
    wb.applyDrafts([prenode], [target]);
    wb.showNode(FLAG_TIP);
    const settled = { node: { label: FLAG_TIP }, workflow_settings: levers };
    wb.applyDetail(FLAG_TIP, settled, null);

    // A lever whose write left the setting where it was: the refetch the
    // acknowledgement asks for repeats the detail on screen.
    const lever = wb.element.querySelector<HTMLButtonElement>("[data-action='toggle-flag-repair']")!;
    lever.click();
    assert.equal(lever.disabled, true);
    wb.actionAck("toggle-flag-repair", FLAG_TIP, true);
    wb.applyDetail(FLAG_TIP, { node: { label: FLAG_TIP }, workflow_settings: { ...levers } }, null);
    const leverAfter = wb.element.querySelector<HTMLButtonElement>("[data-action='toggle-flag-repair']")!;
    assert.notEqual(leverAfter, lever);
    assert.equal(leverAfter.disabled, false);

    // An action whose acknowledgement never arrives is released by the next
    // refresh, whatever it carries. (Clear ⚑ is the exception: it waits for
    // its acknowledgement, so it is not used here.)
    const flag = wb.element.querySelector<HTMLButtonElement>("[data-action='flag']")!;
    flag.click();
    assert.equal(flag.disabled, true);
    wb.applyDrafts([{ ...prenode }], [{ ...target }]);
    const flagAfter = wb.element.querySelector<HTMLButtonElement>("[data-action='flag']")!;
    assert.notEqual(flagAfter, flag);
    assert.equal(flagAfter.disabled, false);
  });

  it("draws a newly catalogued paper into the open passage", () => {
    const { wb, calls } = setup();
    wb.showRegion({ ...scene.regions[0], summary: "See [Sahoo 2018](Sahoo:2018lxl)." });
    assert.equal(wb.element.querySelector("a[data-op-literature]"), null);
    wb.setLiterature(["Sahoo:2018lxl"]);
    wb.element.querySelector<HTMLAnchorElement>("a[data-op-literature]")!.click();
    assert.equal(calls.at(-1)?.method, "openLiterature");
  });
});

describe("workbench text editing", () => {
  it("keeps graph and literature links navigable while prose opens the exact source", () => {
    const { wb, calls, dom } = setup();
    const source = `[result](node:${LOCKED}) and [paper](Sahoo:2018lxl). $x^2$`;
    wb.setLiterature(["Sahoo:2018lxl"]);
    wb.showNode(FLAG_TIP);
    wb.applyDetail(FLAG_TIP, { node: { content: source, description: "A description." } }, null);
    const field = wb.element.querySelector<HTMLElement>("[data-statement]")!;
    for (const anchor of field.querySelectorAll("a")) anchor.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true, cancelable: true }));
    assert.equal(field.classList.contains("op-sf--editing"), false);
    assert.equal(wb.currentLabel(), FLAG_TIP);
    assert.ok(calls.some(c => c.method === "reveal" && c.args[0] === LOCKED));
    assert.ok(calls.some(c => c.method === "openLiterature" && c.args[0] === "Sahoo:2018lxl"));
    field.querySelector("p")!.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    const input = field.querySelector<HTMLTextAreaElement>("textarea")!;
    assert.equal(field.classList.contains("op-sf--editing"), true);
    assert.equal(input.value, source);
    input.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    assert.equal(calls.filter(c => c.method === "saveText").length, 0);
  });

  it("saves the exact draft field on blur without changing its handle", () => {
    const { wb, calls, dom } = setup();
    const stage = { ...scene.hierarchy.stages[0], prenodeLabel: "draft:EDITABLE", state: "resolved" };
    wb.showStage(stage);
    assert.equal(wb.element.querySelector(".op-sf"), null, "truncated previews are never editable");
    wb.applyDetail(stage.prenodeLabel, { draft_handle: stage.prenodeLabel, content: "Before", description: "Original" }, null);
    const field = wb.element.querySelector<HTMLElement>("[data-stage-statement]")!;
    field.querySelector<HTMLElement>(".op-sf-view")!.click();
    const input = field.querySelector<HTMLTextAreaElement>("textarea")!;
    input.value = "After $x^2$";
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    input.blur();
    assert.deepEqual(calls.find(c => c.method === "saveText")?.args, [{
      type: "smartfield:save", fieldId: "node:draft:EDITABLE:content", value: "After $x^2$", baseRevision: "Before",
    }]);
    wb.applyFieldMessage({ type: "smartfield:saved", fieldId: "node:draft:EDITABLE:content", revision: "After $x^2$" });
    assert.match(field.querySelector(".op-sf-status")!.textContent!, /Saved/);
    dom.window.close();
  });

  it("retains the textarea, caret and unsaved edits across graph and detail updates", () => {
    const { wb, dom } = setup();
    wb.showNode(FLAG_TIP);
    wb.applyDetail(FLAG_TIP, { node: { content: "Before", description: "Description" } }, null);
    wb.element.querySelector<HTMLElement>("[data-statement] .op-sf-view")!.click();
    const editor = wb.element.querySelector<HTMLTextAreaElement>("[data-statement] textarea")!;
    editor.value = "My uncommitted change";
    editor.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    editor.setSelectionRange(3, 5);
    wb.applyScene(scene, sets);
    wb.applyDetail(FLAG_TIP, { node: { content: "An external change", description: "Description" } }, null);
    assert.equal(wb.element.querySelector("[data-statement] textarea"), editor);
    assert.equal(editor.value, "My uncommitted change");
    assert.equal(dom.window.document.activeElement, editor);
    assert.equal(editor.selectionStart, 3);
    assert.equal(editor.selectionEnd, 5);
    dom.window.close();
  });

  it("flushes before leaving a passage and retains a failed edit when returning", () => {
    const { wb, calls, dom } = setup();
    wb.showNode(FLAG_TIP);
    wb.applyDetail(FLAG_TIP, { node: { content: "Before" } }, null);
    wb.element.querySelector<HTMLElement>("[data-statement] .op-sf-view")!.click();
    const editor = wb.element.querySelector<HTMLTextAreaElement>("[data-statement] textarea")!;
    editor.value = "Unsent work";
    editor.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    wb.showNode(LOCKED);
    assert.equal(calls.filter(c => c.method === "saveText").length, 1);
    wb.applyFieldMessage({ type: "smartfield:error", fieldId: `node:${FLAG_TIP}:content`, message: "Disconnected" });
    wb.showNode(FLAG_TIP);
    assert.equal(wb.element.querySelector<HTMLTextAreaElement>("[data-statement] textarea")!.value, "Unsent work", "retained edit is available before the detail refetch returns");
    wb.applyDetail(FLAG_TIP, { node: { content: "Before" } }, null);
    assert.equal(wb.element.querySelector<HTMLTextAreaElement>("[data-statement] textarea")!.value, "Unsent work");
    assert.match(wb.element.querySelector("[data-statement] .op-sf-status")!.textContent!, /Disconnected|Saving/);
    dom.window.close();
  });
});

describe("the reader's Critic verdicts", () => {
  const AT = "2026-11-28T14:05:00Z";
  const CRITIC = "calculator-critic";
  const COMPOSED = "calculator-critic--coder-critic";
  const prenode: GraphPayloadNode = {
    label: "RAW_PRENODE", draft_handle: "draft:PLAN", status: "prenode", draft_resolution_state: "open",
    description: "A plan", content_preview: "Preview", dependencies: [LOCKED],
  };

  /** The inspector's form of a stored time, built here from the same time. */
  function localMinute(iso: string): string {
    const d = new Date(iso);
    const p = (n: number) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  }

  function verdict(over: Record<string, unknown> = {}): Record<string, unknown> {
    return {
      critic_role_set: CRITIC, round: 1, verdict: "SERIOUS", feedback: "The sign is wrong.",
      suggested_diff: null, created_at: AT, counts: true, approved: false, ...over,
    };
  }

  function detailWith(verdicts: unknown): Record<string, unknown> {
    const detail: Record<string, unknown> = { node: { label: prenode.label, content: "I(s)", description: "A plan" } };
    if (verdicts !== undefined) detail.critic_verdicts = verdicts;
    return detail;
  }

  /** An unplaced draft's passage, its detail carrying `verdicts`. */
  function openDraft(verdicts: unknown, record: GraphPayloadNode = prenode) {
    const context = setup(false);
    context.wb.applyDrafts([record], []);
    context.wb.showDraft("draft:PLAN");
    context.wb.applyDetail(record.label, detailWith(verdicts) as never, null);
    return context;
  }

  /** A placed Stage's passage, its detail carrying `verdicts`. */
  function openStage(verdicts: unknown, state = "open") {
    const context = setup();
    const handle = "draft:FINITE_DUALITY_ROTATION";
    const stage: SceneStage = {
      ...scene.hierarchy.stages[0], id: handle, presentationId: handle, title: "Finite duality rotation",
      state, memberLabels: [], prenodeLabel: handle, description: "Rotate.", contentPreview: "$F$",
    };
    context.wb.applyDrafts([{ label: handle, draft_handle: handle, status: "prenode",
      draft_resolution_state: state, dependencies: [LOCKED] }], []);
    context.wb.applyScene({ ...scene, hierarchy: { ...scene.hierarchy, stages: [stage] } }, sets);
    context.wb.showStage(stage);
    context.wb.applyDetail(handle, { node: { label: handle, content: "$F$" }, critic_verdicts: verdicts } as never, null);
    return context;
  }

  function groups(wb: { element: HTMLElement }): HTMLElement[] {
    return [...wb.element.querySelectorAll<HTMLElement>('.wb-body [role="group"]')];
  }

  function lineTexts(group: Element): string[] {
    return [...group.querySelectorAll(":scope > div")].map((el) => el.textContent ?? "");
  }

  function folds(group: Element): HTMLDetailsElement[] {
    return [...group.querySelectorAll<HTMLDetailsElement>("details")];
  }

  function openFold(dom: JSDOM, fold: HTMLDetailsElement): void {
    fold.open = true;
    fold.dispatchEvent(new dom.window.Event("toggle"));
  }

  function sections(wb: { element: HTMLElement }): string[] {
    return [...wb.element.querySelectorAll(".wb-body h2.wb-section")].map((el) => el.textContent ?? "");
  }

  it("draws a verdict that applies as its standing and its words, approved or not", () => {
    const date = localMinute(AT);
    for (const [row, line] of [
      [verdict({ verdict: "NOISSUE", approved: true }), `Approved: no issues (${CRITIC}, round 1, ${date})`],
      [verdict({ verdict: "SERIOUS", approved: false }), `Not approved: serious issue(s) (${CRITIC}, round 1, ${date})`],
    ] as const) {
      const { wb } = openDraft([row]);
      const [group] = groups(wb);
      assert.equal(groups(wb).length, 1);
      assert.equal(group.getAttribute("aria-label"), line);
      assert.deepEqual(lineTexts(group), [line]);
      assert.ok(folds(group).every((fold) => !fold.open), "folds start closed");
      assert.ok(!group.textContent!.includes("no longer applies"));
      assert.equal(group.querySelector(".wb-flag-meta"), null, "no muted text");
      assert.ok(!group.classList.contains("stale") && !group.classList.contains("wb-flag"));
    }
  });

  it("puts each of the five verdicts in words, prints no code and colours no line by its word", () => {
    const codes = ["FATAL", "SERIOUS", "WARNING", "MINOR", "NOISSUE"];
    const { wb } = openDraft(codes.map((code, index) => verdict({ verdict: code, round: 5 - index, critic_role_set: `critic-${index}` })));
    assert.deepEqual(groups(wb).map((group) => lineTexts(group)[0].replace(/ \(.*$/, "")), [
      "Not approved: fatal issue(s)",
      "Not approved: serious issue(s)",
      "Not approved: warning(s)",
      "Not approved: minor issue(s)",
      "Not approved: no issues",
    ]);
    const block = groups(wb).map((group) => group.textContent).join(" ");
    for (const code of codes) assert.ok(!block.includes(code), code);
    const drawn = groups(wb).map((group) => `${group.className}|${group.querySelector("div")!.className}|${group.querySelector("div")!.getAttribute("style")}`);
    assert.equal(new Set(drawn).size, 1, "every line is drawn alike, whatever its word");
    for (const group of groups(wb)) assert.equal(group.querySelector(".ok, .bad, .warm, .wb-chip"), null);
  });

  it("puts the latest verdict where it applies no longer in the stale box, opening with its words and no standing", () => {
    const date = localMinute(AT);
    for (const [code, words] of [["NOISSUE", "No issues"], ["SERIOUS", "Serious issue(s)"]] as const) {
      const { wb } = openDraft([verdict({ verdict: code, approved: false, counts: false, changed_since: ["content"] })]);
      const [group] = groups(wb);
      const line = `${words} (${CRITIC}, round 1, ${date})`;
      assert.ok(group.classList.contains("wb-flag") && group.classList.contains("stale"), `${code}: the stale box, not the flag's`);
      assert.equal(group.getAttribute("aria-label"), line);
      assert.deepEqual(lineTexts(group), ["⧗ latest verdict, no longer applies", line, "changed since the verdict: Statement"]);
      const [label, own, changed] = [...group.querySelectorAll(":scope > div")];
      assert.ok(!label.classList.contains("wb-flag-meta"), "the label in the foreground");
      assert.ok(own.classList.contains("wb-flag-meta") && changed.classList.contains("wb-flag-meta"));
      assert.ok(!/approved/i.test(group.textContent!), `${code} carries no standing`);
    }
  });

  it("shows the lapsed verdict beside an older one that applies, and two that apply, in the order served", () => {
    let { wb } = openDraft([
      verdict({ critic_role_set: COMPOSED, round: 2, counts: false, changed_since: [] }),
      verdict({ critic_role_set: CRITIC, round: 1, verdict: "NOISSUE", approved: true }),
    ]);
    const [lapsed, applies] = groups(wb);
    assert.ok(lapsed.classList.contains("stale"));
    assert.match(lapsed.getAttribute("aria-label")!, new RegExp(`^Serious issue\\(s\\) \\(${COMPOSED}, round 2,`));
    assert.ok(!applies.classList.contains("stale"));
    assert.match(applies.getAttribute("aria-label")!, new RegExp(`^Approved: no issues \\(${CRITIC}, round 1,`));

    ({ wb } = openDraft([
      verdict({ critic_role_set: COMPOSED, round: 2, verdict: "MINOR" }),
      verdict({ critic_role_set: CRITIC, round: 1, verdict: "NOISSUE", approved: true }),
    ]));
    assert.deepEqual(groups(wb).map((group) => group.getAttribute("aria-label")!.replace(/ \(.*$/, "")), [
      "Not approved: minor issue(s)",
      "Approved: no issues",
    ]);
    assert.equal(wb.element.querySelector(".wb-verdict.stale"), null);
  });

  it("prints a stored round 0 as round 0", () => {
    const { wb } = openDraft([verdict({ round: 0 })]);
    assert.match(lineTexts(groups(wb)[0])[0], new RegExp(`\\(${CRITIC}, round 0, `));
  });

  it("stands between the Statement and Depends on, for an unplaced draft and for a Stage", () => {
    for (const { wb } of [openDraft([verdict()]), openStage([verdict()])]) {
      const headings = sections(wb);
      const at = headings.indexOf("Critic verdict");
      assert.deepEqual(headings.slice(at - 1, at + 2), ["Statement", "Critic verdict", "Depends on (1)"]);
      const heading = [...wb.element.querySelectorAll(".wb-body h2.wb-section")][at];
      const statement = wb.element.querySelector("[data-stage-statement]")!;
      const [group] = groups(wb);
      assert.ok(statement.compareDocumentPosition(heading) & 4, "after the statement");
      assert.ok(heading.compareDocumentPosition(group) & 4, "the verdict under its heading");
      assert.ok(group.compareDocumentPosition([...wb.element.querySelectorAll(".wb-body h2.wb-section")][at + 1]) & 4);
    }
  });

  it("draws no block for an empty list, an absent key, a bare record, or a draft no longer open", () => {
    for (const verdicts of [[], undefined]) {
      const { wb } = openDraft(verdicts);
      assert.ok(!sections(wb).includes("Critic verdict"));
      assert.deepEqual(groups(wb), []);
    }
    const bare = openStage(undefined);
    bare.wb.applyDetail("draft:FINITE_DUALITY_ROTATION", { draft_handle: "draft:FINITE_DUALITY_ROTATION", content: "$F$" }, null);
    assert.ok(!sections(bare.wb).includes("Critic verdict"));

    assert.ok(!sections(openStage([verdict()], "resolved").wb).includes("Critic verdict"));
    assert.ok(!sections(openDraft([verdict()], { ...prenode, draft_resolution_state: "abandoned" }).wb).includes("Critic verdict"));
    // The draft leaves the open state while its passage still holds the detail.
    const { wb } = openDraft([verdict()]);
    assert.ok(sections(wb).includes("Critic verdict"));
    wb.applyDrafts([{ ...prenode, draft_resolution_state: "abandoned" }], []);
    assert.equal(wb.currentLabel(), prenode.label);
    assert.ok(!sections(wb).includes("Critic verdict"));
  });

  it("names what changed by the reader's headings, in the order served, and nothing where nothing is recorded", () => {
    let { wb } = openDraft([verdict({ counts: false, changed_since: [] })]);
    assert.equal(lineTexts(groups(wb)[0]).length, 2, "no line of what changed");
    ({ wb } = openDraft([verdict({ counts: false, changed_since: [
      "paper_references", "content", "dependencies", "description", "dependency LEMMA_A", "dependency draft:LEMMA_B",
    ] })]));
    assert.equal(
      lineTexts(groups(wb)[0])[2],
      "changed since the verdict: paper references, Statement, Depends on, Description, dependency Lemma a, dependency Lemma b",
    );
  });

  it("dates a verdict in the inspector's local form, under a zone that is not UTC", () => {
    const zone = process.env.TZ;
    process.env.TZ = "Asia/Kolkata";
    try {
      const expected = localMinute(AT);
      assert.notEqual(expected, "2026-11-28 14:05", "the zone is not UTC");
      const { wb } = openDraft([verdict()]);
      assert.equal(lineTexts(groups(wb)[0])[0], `Not approved: serious issue(s) (${CRITIC}, round 1, ${expected})`);
    } finally {
      if (zone === undefined) delete process.env.TZ;
      else process.env.TZ = zone;
    }
  });

  it("reads the feedback as prose: TeX typeset, code and markup as text, line breaks kept, a lone $ as written", () => {
    const { wb, dom } = openDraft([verdict({ feedback: "The `sign` of $\\theta$ is <b>wrong</b>,\nsee below.\n\nThe run costs $5 per node." })]);
    const feedback = wb.element.querySelector<HTMLElement>("[data-verdict-feedback]")!;
    assert.ok(feedback.textContent!.includes("[tex:\\theta]"), feedback.textContent!);
    assert.equal(feedback.querySelector("code.md-code")?.textContent, "sign");
    assert.equal(feedback.querySelector("b"), null);
    assert.equal(feedback.querySelectorAll("p").length, 2);
    assert.ok(feedback.textContent!.includes("<b>wrong</b>,\nsee below."), feedback.textContent!);
    assert.ok(feedback.textContent!.includes("The run costs $5 per node."), feedback.textContent!);
    assert.equal(dom.window.getComputedStyle(feedback).whiteSpace, "pre-line");
  });

  it("draws a suggested diff in a pre that wraps, its lines kept and its math typeset, a lone $ as written", () => {
    const { wb, dom } = openDraft([verdict({ suggested_diff: "- a line\n- the $x^2$ term\n+ costs $5" })]);
    const diff = wb.element.querySelector<HTMLElement>("[data-verdict-diff]")!;
    assert.equal(diff.tagName, "PRE");
    assert.equal(diff.querySelector("ul, li, p"), null);
    assert.equal(diff.textContent, "- a line\n- the [tex:x^2] term\n+ costs $5");
    assert.equal(dom.window.getComputedStyle(diff).whiteSpace, "pre-wrap");
  });

  it("has no Suggested diff fold for a verdict without one", () => {
    let { wb } = openDraft([verdict({ suggested_diff: null })]);
    assert.deepEqual(folds(groups(wb)[0]).map((fold) => fold.querySelector("summary")!.textContent), ["Feedback"]);
    ({ wb } = openDraft([verdict({ suggested_diff: "+ x" })]));
    assert.deepEqual(folds(groups(wb)[0]).map((fold) => fold.querySelector("summary")!.textContent), ["Feedback", "Suggested diff"]);
  });

  it("keeps an open fold open across the detail, a scene and a draft message, that fold alone, until another subject", () => {
    const first = verdict({ critic_role_set: CRITIC, round: 1, suggested_diff: "+ a" });
    const beside = verdict({ critic_role_set: COMPOSED, round: 1, suggested_diff: "+ b" });
    const { wb, dom } = openDraft([first, beside]);
    openFold(dom, folds(groups(wb)[0])[0]);

    wb.applyDetail(prenode.label, detailWith([first, beside]) as never, null);
    wb.applyScene(scene, sets);
    wb.applyDrafts([prenode], []);
    const [own, other] = groups(wb);
    assert.equal(folds(own)[0].open, true, "the open fold is put back");
    assert.equal(folds(own)[1].open, false, "the verdict's other fold stays closed");
    assert.equal(folds(other)[0].open, false, "the same fold of another Critic's verdict stays closed");

    wb.applyDetail(prenode.label, detailWith([verdict({ critic_role_set: CRITIC, round: 2, suggested_diff: "+ a" }), beside]) as never, null);
    assert.equal(folds(groups(wb)[0])[0].open, false, "a later round's verdict of the same Critic arrives closed");

    wb.applyDetail(prenode.label, detailWith([first, beside]) as never, null);
    assert.equal(folds(groups(wb)[0])[0].open, true);
    wb.showNode(LOCKED);
    wb.showDraft("draft:PLAN");
    wb.applyDetail(prenode.label, detailWith([first, beside]) as never, null);
    assert.ok(groups(wb).every((group) => folds(group).every((fold) => !fold.open)), "another subject starts closed");
  });

  it("says the same words as the Node Inspector, each view in its own case, the folds alike", () => {
    const verdicts = [
      verdict({ critic_role_set: COMPOSED, round: 2, counts: false, changed_since: ["content", "dependencies", "dependency draft:LEMMA_A"] }),
      verdict({ critic_role_set: CRITIC, round: 1, verdict: "NOISSUE", approved: true, suggested_diff: "+ x" }),
    ];
    const page = new JSDOM('<!doctype html><html><body><div id="content"></div></body></html>', { runScripts: "outside-only" });
    (page.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({ postMessage: () => undefined });
    installSmartFieldRuntime(page);
    page.window.eval(nodeInspectorClientScript());
    page.window.dispatchEvent(new page.window.MessageEvent("message", { data: { type: "node", detail: {
      node: { label: "draft:PLAN", status: "prenode", description: "A plan", content: "I(s)", tags: [] },
      draft_handle: "draft:PLAN", draft_resolution_state: "open", critic_verdicts: verdicts,
    } } }));
    const inspector = [...page.window.document.querySelectorAll('#content [role="group"]')];
    const { wb } = openDraft(verdicts);
    const reader = groups(wb);

    assert.ok([...page.window.document.querySelectorAll(".rail")].some((el) => el.textContent === "Critic Verdict"));
    assert.ok(sections(wb).includes("Critic verdict"));
    const inspectorLines = inspector.map((group) => [...group.querySelectorAll(":scope > p")].map((el) => el.textContent));
    const readerLines = reader.map(lineTexts);
    assert.deepEqual(inspectorLines[0], [
      "⧗ Latest verdict, no longer applies",
      readerLines[0][1],
      "Changed since the verdict: Statement, Rests On, dependency Lemma a",
    ]);
    assert.deepEqual(readerLines[0], [
      "⧗ latest verdict, no longer applies",
      inspectorLines[0][1],
      "changed since the verdict: Statement, Depends on, dependency Lemma a",
    ]);
    assert.deepEqual(inspectorLines[1], readerLines[1]);
    assert.deepEqual(
      inspector.map((group) => [...group.querySelectorAll("summary")].map((el) => el.textContent)),
      reader.map((group) => [...group.querySelectorAll("summary")].map((el) => el.textContent)),
    );
    assert.deepEqual(inspector.map((group) => group.getAttribute("aria-label")), reader.map((group) => group.getAttribute("aria-label")));
  });
  it("hands markup in a Critic's key and in what changed to the page as text", () => {
    const key = 'a"><img src=x onerror=1>&co';
    const { wb } = openDraft([
      verdict({ critic_role_set: key, round: 2, counts: false, changed_since: ['<b>x</b> & "q"', "dependency <i>LEMMA</i>"] }),
      verdict({ critic_role_set: key, round: 1, verdict: "NOISSUE", approved: true }),
    ]);
    assert.equal(wb.element.querySelector(".wb-body img, .wb-body b, .wb-body i"), null, "nothing served is injected");
    const [lapsed, applies] = groups(wb);
    const date = localMinute(AT);
    assert.equal(lapsed.getAttribute("aria-label"), `Serious issue(s) (${key}, round 2, ${date})`);
    assert.deepEqual(lineTexts(lapsed).slice(1), [
      `Serious issue(s) (${key}, round 2, ${date})`,
      'changed since the verdict: <b>x</b> & "q", dependency <i>lemma</i>',
    ]);
    assert.equal(applies.getAttribute("aria-label"), `Approved: no issues (${key}, round 1, ${date})`);
    assert.deepEqual(lineTexts(applies), [`Approved: no issues (${key}, round 1, ${date})`]);
  });

  it("keeps the keyboard focus on a fold's summary across a redraw", () => {
    const { wb, dom } = openDraft([verdict({ suggested_diff: "+ a" }), verdict({ critic_role_set: COMPOSED })]);
    const summary = folds(groups(wb)[0])[1].querySelector<HTMLElement>("summary")!;
    summary.focus();
    assert.equal(dom.window.document.activeElement, summary);
    // A detail that differs, so the passage is drawn again (an identical
    // repeat leaves it standing).
    const changed = detailWith([verdict({ suggested_diff: "+ a" }), verdict({ critic_role_set: COMPOSED })]);
    changed.node = { label: prenode.label, content: "I(s)", description: "A revised plan" };
    wb.applyDetail(prenode.label, changed as never, null);
    const active = dom.window.document.activeElement as HTMLElement;
    assert.notEqual(active, summary, "the passage was rebuilt");
    assert.equal(active.tagName, "SUMMARY");
    assert.equal((active.parentElement as HTMLElement).dataset.verdictFold, JSON.stringify([CRITIC, 1, "diff"]));
  });

  it("shows no verdict of the draft it leaves on the next draft's passage", () => {
    const other: GraphPayloadNode = { ...prenode, label: "RAW_OTHER", draft_handle: "draft:OTHER" };
    const { wb } = setup(false);
    wb.applyDrafts([prenode, other], []);
    wb.showDraft("draft:PLAN");
    wb.applyDetail(prenode.label, detailWith([verdict()]) as never, null);
    assert.equal(groups(wb).length, 1);
    wb.showDraft("draft:OTHER");
    assert.equal(wb.currentLabel(), "RAW_OTHER");
    assert.deepEqual(groups(wb), []);
    assert.ok(!sections(wb).includes("Critic verdict"));
  });
});
