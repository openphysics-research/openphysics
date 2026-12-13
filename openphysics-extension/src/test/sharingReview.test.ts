import { strict as assert } from "node:assert";
import { test } from "node:test";
import { JSDOM } from "jsdom";
import { createSharingReview, reviewVersions, type ReviewComparison } from "../webview/sharing/review";
import type { SharingChoice } from "../types";

const source = "origin-1:" + "a".repeat(64);
const comparison = "origin-1:" + "b".repeat(64);

const choice: SharingChoice = {
  choice_id: "unit:node:held@identity", kind: "alternatives", unit: { family: "node", id: "held" },
  fields: ["content"], selected: null, options: ["workspace", source], sources: [source],
  contribution: null, related: null,
};

function side(label: string, content: unknown, shape: "unit" | "file" | "directory" = "unit") {
  return { side: label, role: "Selected record", family: shape === "directory" ? "imported_material" : "node",
    id: "held", shape, content };
}

function mount() {
  const dom = new JSDOM("<!doctype html><div id='evidence'></div>");
  const host = dom.window.document.getElementById("evidence")!;
  const api = createSharingReview(dom.window as unknown as Window, {
    render(tex, element) { element.dataset.testTex = tex; element.textContent = tex; },
  });
  const show = (sides: ReviewComparison["sides"], selected = choice) => api.render(host, {
    sides, choice: selected, sources: [source], selected: selected.selected, canInspect: true,
    sideName: (key) => key === source ? "Ada · Calculation" : "Shared comparison",
  });
  return { dom, host, api, show };
}

test("held review compares rendered science and marked source with an explicitly supplied comparison", () => {
  const { dom, host, show } = mount();
  show([
    side("workspace", { content: "**Energy** is $E=mc^2$ in ours." }),
    side(source, { content: "**Energy** is $E=mc^2$ in theirs." }),
    side(comparison, { content: "Previous result." }),
  ]);
  assert.equal(host.querySelectorAll("[data-test-tex]").length, 2);
  assert.equal(host.querySelector(".sh-review-rendered strong")?.textContent, "Energy");
  assert.equal(host.querySelector(`[data-side="${comparison}"]`), null);
  host.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click();
  assert.match(host.querySelector(`[data-side="${comparison}"]`)!.textContent!, /Previous result/);
  const sourceMode = [...host.querySelectorAll("button")].find((button) => button.textContent === "Source")!;
  sourceMode.click();
  assert.match(host.querySelector("[data-side=workspace] del")!.textContent!, /ours/);
  assert.match(host.querySelector(`[data-side="${source}"] ins`)!.textContent!, /theirs/);
  assert.equal(host.querySelector(`[data-side="${source}"] [data-inspect-choice]`)?.getAttribute("data-inspect-choice"), choice.choice_id);
  dom.window.close();
});

for (const identical of [true, false]) {
  test(`held directory metadata stays in each column with identical listings: ${identical}`, () => {
    const {dom, host, show} = mount();
    const members = [{path: "notes.tex", size: 12, object: "ours"}];
    show([side("workspace", {members}, "directory"), side(source, {members: identical ? members : [
      {path: "notes.tex", object: "theirs"}, {path: "extra.tex", size: 3, object: "extra"},
    ]}, "directory")]);
    const field = [...host.querySelectorAll(".sh-review-field")].find(item => item.querySelector("h4")?.textContent === "notes.tex")!;
    const columns = [...field.querySelectorAll(".sh-review-column-body")].map(node => node.textContent);
    assert.match(columns[0]!, /ours/);
    assert.match(columns[0]!, /12/);
    assert.match(columns[1]!, identical ? /ours/ : /theirs/);
    if (!identical) assert.doesNotMatch(columns[1]!, /size/);
    assert.equal(host.querySelectorAll("[data-inspect-member]").length, 0);
    assert.deepEqual([...host.querySelectorAll("[data-inspect-choice]")].map(link => link.getAttribute("data-inspect-side")), ["workspace", source]);
    dom.window.close();
  });
}

test("Diff directory members keep their native side and identity", () => {
  const {dom, host, api} = mount();
  api.renderDiff(host, ["workspace", source].map((side, i) => ({
    side, family: "record_directory", id: "dir-" + i, shape: "directory", title: side,
    content: {members: [{path: "notes.tex", size: i, object: "digest-" + i}]},
  })));
  assert.deepEqual([...host.querySelectorAll<HTMLElement>("[data-inspect-member]")].map(link =>
    [link.dataset.inspectSide, link.dataset.inspectId, link.dataset.inspectMember]),
    [["workspace", "dir-0", "notes.tex"], [source, "dir-1", "notes.tex"]]);
  dom.window.close();
});

test("overlap pairs the offered incoming paper with the related workspace paper", () => {
  const arxiv = "arxiv:2501.00001", doi = "doi:10.1/x";
  const paper = (who: string, role: string, id: string, content: unknown) =>
    ({...side(who, content), role, id, family: "literature_entry"});
  const held = [paper("workspace", "Selected record", doi, null), paper(source, "Selected record", doi, {title: "Journal"}),
    paper("workspace", "Related record", arxiv, {title: "Ours"}), paper(source, "Related record", arxiv, {title: "Preprint"})];
  const split = (rows: typeof held) => reviewVersions({kind: "overlap"}, rows);
  assert.deepEqual(split(held), {versions: [held[2], held[1]], related: [held[3]]});
  const same = held.map(row => ({...row, id: arxiv, content: row.side === "workspace" ? held[2].content : held[3].content}));
  assert.deepEqual(split(same), {versions: [same[2], same[1]], related: []});
  for (const rows of [held.filter(row => row !== held[1]), held.map(row => row === held[1] ? {...row, content: null} : row)]) {
    assert.equal(split(rows).versions.find(row => row.side === source), held[3]);
  }
});

test("binary or unavailable files expose metadata and textual files show marked bytes", () => {
  const { dom, host, show } = mount();
  const file = (object: string, data: string, encoding: string) => ({ path: "proof.tex", object, size: data.length, data, encoding });
  const fileChoice = { ...choice, fields: ["object"] };
  show([side("workspace", file("ours", "ours", "utf-8"), "file"), side(source, file("theirs", "theirs", "utf-8"), "file")], fileChoice);
  assert.equal(host.querySelector(".sh-review-field h4")?.textContent, "Data");
  assert.equal(host.querySelector(".sh-review-field del")?.textContent, "ours");
  show([side("workspace", file("ours", "ours", "utf-8"), "file"), side(source, file("theirs", "AAAA", "base64"), "file")], fileChoice);
  assert.equal(host.querySelector(".sh-review-field h4")?.textContent, "Size");
  assert.match(host.textContent!, /theirs/);
  assert.doesNotMatch(host.textContent!, /AAAA/);
  dom.window.close();
});

test("Diff retains native identities, workspace reference links, absent sides and database warnings", () => {
  const { dom, host, api } = mount();
  api.renderDiff(host, [
    { side: "workspace", family: "node", id: "native-left", title: "Workspace", content: { target: "goal-l" },
      references: [{ field: "target", family: "goal", id: "goal-l", name: "Local goal" }] },
    { side: source, family: "prenode", id: "native-right", title: "Ada", error: "Could not read the side", databaseWarning: "Modified database" },
  ], ["target"]);
  assert.match(host.textContent!, /Could not read the side/);
  assert.match(host.textContent!, /Ada · Modified database/);
  assert.equal(host.querySelector("[data-inspect-name='Local goal']")?.getAttribute("data-inspect-side"), "workspace");
  assert.equal(host.querySelector("[data-side='workspace'] [data-inspect-id='native-left']")?.getAttribute("data-inspect-family"), "node");
  dom.window.close();
});

test("Diff shows all requested changed fields together while preserving other fields", () => {
  const { dom, host, api } = mount();
  api.renderDiff(host, [
    { side: "workspace", family: "node", id: "left", title: "Workspace", content: { content: "Old", variables_introduced: ["x"], label: "Same" } },
    { side: source, family: "node", id: "right", title: "Ada", content: { content: "New", variables_introduced: ["y"], label: "Same" } },
  ], ["content", "variables_introduced"]);
  const visible = [...host.querySelectorAll(":scope > .sh-review-field h4")].map((node) => node.textContent);
  assert.deepEqual(visible, ["Statement", "Variables introduced"]);
  assert.ok(host.querySelector("details .sh-review-field"));
  dom.window.close();
});
