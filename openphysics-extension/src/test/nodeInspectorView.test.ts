import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import * as fs from "node:fs";
import * as path from "node:path";
import { JSDOM } from "jsdom";

import { nodeInspectorClientScript, nodeInspectorStyles } from "../nodeInspectorView";
import { smartFieldStyles } from "../smartFieldView";
import { installSmartFieldRuntime } from "./smartFieldRuntime";
import { installKatexStub, mathSources } from "./katexStub";

const fixture = JSON.parse(
  fs.readFileSync(path.join(process.cwd(), "src", "test", "fixtures", "inspector-detail.json"), "utf8"),
) as { detail: any; blame: any; context: any; flagRepairMode: boolean };

const LABEL = "RAYCHAUDHURI_NULL_CONGRUENCE";

function setup() {
  const dom = new JSDOM('<!doctype html><html><body class="vscode-dark"><div id="content"></div></body></html>', {
    runScripts: "outside-only",
  });
  const posts: any[] = [];
  (dom.window as any).acquireVsCodeApi = () => ({ postMessage: (m: unknown) => posts.push(m) });
  installSmartFieldRuntime(dom);
  dom.window.eval(nodeInspectorClientScript());
  return { dom, posts };
}

function deliver(dom: JSDOM, data: unknown): void {
  dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data }));
}

function showFixture(dom: JSDOM, detail = fixture.detail): void {
  deliver(dom, {
    type: "node",
    detail,
    blame: fixture.blame,
    context: fixture.context,
    flagRepairMode: fixture.flagRepairMode,
  });
}

function texts(dom: JSDOM, selector: string): string[] {
  return [...dom.window.document.querySelectorAll(selector)].map((el) => el.textContent ?? "");
}

describe("node inspector view", () => {
  it("explains that normal edit permissions apply after unlocking", () => {
    const { dom } = setup();
    showFixture(dom, { ...fixture.detail, node: { ...fixture.detail.node, status: "locked" } });
    const unlock = dom.window.document.querySelector<HTMLButtonElement>('[data-action="unlock"]')!;
    assert.equal(unlock.title, "Remove the lock. The node’s usual edit permissions apply.");
    dom.window.close();
  });

  it("shows both flags and sends the painted token with Clear", () => {
    const { dom, posts } = setup();
    showFixture(dom, {
      ...fixture.detail,
      node: { ...fixture.detail.node, flag_source: "direct", flag_inherited_from: "UPSTREAM" },
      flag_token: "painted",
    });
    const doc = dom.window.document;
    assert.ok(doc.querySelector('.flag-flow [data-nav="UPSTREAM"]'));
    assert.ok(texts(dom, ".head .chip").includes("⚑ flagged"));
    assert.ok(texts(dom, ".head .chip").includes("⚑ inherited"));
    doc.querySelector<HTMLButtonElement>('[data-action="flag"]')!.click();
    assert.deepEqual({ ...posts.at(-1) }, { type: "flag", label: LABEL });
    assert.match(doc.querySelector(".decision")!.textContent!, /A substantive edit keeps its own flag/);
    doc.querySelector<HTMLButtonElement>('[data-action="clear-flag"]')!.click();
    assert.deepEqual({ ...posts.at(-1) }, { type: "clear-flag", label: LABEL, flag_token: "painted" });
    dom.window.close();
  });

  it("links inherited-only flags to the tip in the inspector and in dependency lists", () => {
    const { dom, posts } = setup();
    const link = { label: "DUAL", status: "locked", flagged: true, flag_source: "direct", flag_inherited_from: "TIP" };
    showFixture(dom, {
      ...fixture.detail,
      node: { ...fixture.detail.node, flag_source: "inherited", flag_source_label: null, flag_inherited_from: "TIP" },
      dependency_details: [link],
      dependent_details: [{ ...link, label: "CHILD" }],
    });
    const doc = dom.window.document;
    assert.equal(doc.querySelector('[data-action="clear-flag"]'), null);
    doc.querySelector<HTMLElement>('.flag-flow [data-nav="TIP"]')!.click();
    assert.deepEqual({ ...posts.at(-1) }, { type: "navigate", label: "TIP" });
    for (const label of ["DUAL", "CHILD"]) {
      assert.match(doc.querySelector(`.duo [data-nav="${label}"]`)!.textContent!, /⚑ flagged.*⚑ inherited/);
      const row = doc.querySelector(`.duo [data-nav="${label}"]`)!;
      const source = row.querySelector<HTMLButtonElement>('button[data-nav="TIP"]')!;
      const member = row.querySelector<HTMLButtonElement>(`button[data-nav="${label}"]`)!;
      assert.equal(source.tabIndex, 0);
      assert.equal(member.tabIndex, 0);
      const count = posts.length;
      source.click();
      assert.equal(posts.length, count + 1);
      assert.deepEqual({ ...posts.at(-1) }, { type: "navigate", label: "TIP" });
      member.click();
      assert.deepEqual({ ...posts.at(-1) }, { type: "navigate", label });
    }
    dom.window.close();
  });

  it("disables Clear immediately and across a repaint until its host finishes", () => {
    const { dom, posts } = setup();
    const detail = { ...fixture.detail, flag_token: null };
    const clear = () => dom.window.document.querySelector<HTMLButtonElement>('[data-action="clear-flag"]')!;
    showFixture(dom, detail);
    clear().click();
    assert.equal(clear().disabled, true);
    clear().click();
    showFixture(dom, { ...detail, node: { ...detail.node, flag_reason: "updated reason" } });
    assert.equal(clear().disabled, true);
    clear().click();
    assert.equal(posts.filter((m) => m.type === "clear-flag").length, 1);
    deliver(dom, { type: "clear-flag-finished", label: LABEL });
    assert.equal(clear().disabled, false);
    dom.window.close();
  });

  it("keeps the old single mark and the legacy prenode Clear without a token", () => {
    const { dom, posts } = setup();
    const doc = dom.window.document;
    showFixture(dom, {
      ...fixture.detail,
      node: { ...fixture.detail.node, flag_source: "inherited", flag_source_label: "OLD_TIP" },
    });
    assert.ok(doc.querySelector('.flag-flow [data-nav="OLD_TIP"]'));
    assert.ok(!texts(dom, ".head .chip").includes("⚑ flagged"));
    assert.equal(doc.querySelector('[data-action="clear-flag"]'), null);

    showFixture(dom, {
      ...fixture.detail,
      draft_handle: "draft:OLD",
      node: { ...fixture.detail.node, label: "draft:OLD", status: "prenode", flag_source: "direct" },
    });
    assert.ok(texts(dom, ".head .chip").includes("⚑ flagged"));
    assert.ok(!texts(dom, ".head .chip").includes("⚑ inherited"));
    assert.equal(doc.querySelector('[data-action="flag"]'), null);
    assert.equal(doc.getElementById("flagRepairToggle"), null);
    doc.querySelector<HTMLButtonElement>('[data-action="clear-flag"]')!.click();
    assert.deepEqual({ ...posts.at(-1) }, { type: "clear-flag", label: "draft:OLD", flag_token: null });
    dom.window.close();
  });
  it("settles both saves for the original node before drawing a queued subject", async () => {
    const { dom, posts } = setup();
    try {
      showFixture(dom);
      const fieldId = `node:${LABEL}:content`;
      const field = dom.window.document.querySelector<HTMLElement>(`[data-sf-id="${fieldId}"]`)!;
      field.querySelector<HTMLElement>(".op-sf-view")!.click();
      const editor = field.querySelector("textarea")!;
      const type = (value: string) => {
        editor.value = value;
        editor.dispatchEvent(new dom.window.Event("input"));
      };
      const saves = () => posts.filter(post => post.type === "smartfield:save");
      type("First autosave");
      await new Promise(resolve => dom.window.setTimeout(resolve, 1050));
      assert.equal(saves().length, 1);
      assert.equal(dom.window.document.activeElement, editor);
      type("More text while saving");
      showFixture(dom, { ...fixture.detail, node: { ...fixture.detail.node, label: "OTHER_NODE" } });
      editor.blur();
      await new Promise(resolve => dom.window.setTimeout(resolve, 200));
      deliver(dom, { type: "smartfield:saved", fieldId, revision: "saved-1" });
      assert.deepEqual(saves().map(({ fieldId, value, baseRevision }) => [fieldId, value, baseRevision]), [
        [fieldId, "First autosave", null],
        [fieldId, "More text while saving", "saved-1"],
      ]);
      assert.ok(field.isConnected);
      deliver(dom, { type: "smartfield:saved", fieldId, revision: "saved-2" });
      assert.equal(dom.window.document.querySelector(".label-row code")?.textContent, "OTHER_NODE");
    } finally {
      dom.window.close();
    }
  });

  for (const exit of ["blur", "cancel", "save"] as const) {
    it(`draws the latest detail after a smart field exits by ${exit}`, async () => {
      const { dom, posts } = setup();
      try {
        showFixture(dom);
        const fieldId = `node:${LABEL}:content`;
        const field = dom.window.document.querySelector<HTMLElement>(`[data-sf-id="${fieldId}"]`)!;
        field.querySelector<HTMLElement>(".op-sf-view")!.click();
        const editor = field.querySelector("textarea")!;
        const changed = (title: string) => ({
          ...fixture.detail,
          change_history: [{ operation: "update", field: title, created_at: "2026-08-03" }],
        });
        showFixture(dom, changed("first external update"));
        showFixture(dom, changed("latest external update"));
        assert.ok(field.classList.contains("op-sf--editing"));
        assert.doesNotMatch(texts(dom, ".hist .fld").join(), /latest external update/);
        if (exit === "cancel") {
          editor.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape" }));
        } else {
          if (exit === "save") {
            editor.value = "My edit";
            editor.dispatchEvent(new dom.window.Event("input"));
          }
          editor.blur();
        }
        if (exit === "save") {
          assert.equal(posts.at(-1)?.type, "smartfield:save");
        }
        await new Promise(resolve => dom.window.setTimeout(resolve, 200));
        assert.deepEqual(texts(dom, ".hist .fld"), ["latest external update"]);
        if (exit === "save") {
          assert.ok(field.isConnected, "the redraw keeps the field awaiting its save reply");
          deliver(dom, { type: "smartfield:saved", fieldId, revision: "saved" });
          assert.equal(field.querySelector(".op-sf-status")?.textContent, "Saved");
          assert.equal(field.querySelector(".op-sf-view")?.textContent, "My edit");
        }
      } finally {
        dom.window.close();
      }
    });
  }

  it("drops a deferred detail when another node arrives", async () => {
    const { dom } = setup();
    try {
      showFixture(dom);
      const field = dom.window.document.querySelector<HTMLElement>(`[data-sf-id="node:${LABEL}:content"]`)!;
      field.querySelector<HTMLElement>(".op-sf-view")!.click();
      const editor = field.querySelector("textarea")!;
      showFixture(dom, { ...fixture.detail, node: { ...fixture.detail.node, content: "Old node update" } });
      showFixture(dom, { ...fixture.detail, node: { ...fixture.detail.node, label: "OTHER_NODE", content: "Other statement" } });
      editor.blur();
      await new Promise(resolve => dom.window.setTimeout(resolve, 200));
      assert.match(dom.window.document.body.textContent!, /Other statement/);
      assert.doesNotMatch(dom.window.document.body.textContent!, /Old node update/);
    } finally {
      dom.window.close();
    }
  });

  it("keeps a draft's surviving description read-only when its text origin is gone", () => {
    const { dom } = setup();
    deliver(dom, {
      type: "node", detail: {
        draft_handle: "draft:DELETED", origin_label: null, description: "Retained description", content: null,
      },
    });
    assert.match(dom.window.document.querySelector("[data-tex-draft-description]")!.textContent!, /Retained description/);
    assert.equal(dom.window.document.querySelector("[data-sf-mount]"), null);
    dom.window.close();
  });

  it("edits description and statement for bare resolved drafts without mounting private notes", () => {
    const { dom, posts } = setup();
    deliver(dom, {
      type: "node", detail: {
        label: "draft:D", draft_handle: "draft:D", resolution_state: "resolved",
        description: "Retained plan", content: "Retained statement", target_labels: ["A", "B"],
      },
    });
    const description = dom.window.document.querySelector<HTMLElement>('[data-sf-id="node:draft:D:description"]')!;
    const statement = dom.window.document.querySelector<HTMLElement>('[data-sf-id="node:draft:D:content"]')!;
    assert.ok(description.textContent!.includes("Retained plan"));
    assert.ok(statement.textContent!.includes("Retained statement"));
    assert.equal(dom.window.document.querySelector('[data-sf-id="node:draft:D:notes"]'), null);
    statement.querySelector<HTMLElement>(".op-sf-view")!.click();
    const editor = statement.querySelector<HTMLTextAreaElement>("textarea")!;
    editor.value = "Revised retained statement";
    editor.dispatchEvent(new dom.window.Event("input"));
    editor.dispatchEvent(new dom.window.Event("blur"));
    assert.deepEqual({ ...posts.at(-1) }, {
      type: "smartfield:save", fieldId: "node:draft:D:content", value: "Revised retained statement", baseRevision: null,
    });
    dom.window.close();
  });

  it("uses catalog keys for literature links without editing the statement", () => {
    const { dom, posts } = setup();
    const detail = JSON.parse(JSON.stringify(fixture.detail));
    detail.node.content = "Read [Sahoo 2018](Sahoo:2018lxl).";
    deliver(dom, {
      type: "node", detail, blame: fixture.blame, context: fixture.context,
      literatureKeys: ["Sahoo:2018lxl"],
    });
    const statement = dom.window.document.querySelector('[data-sf-id="node:RAYCHAUDHURI_NULL_CONGRUENCE:content"]')!;
    statement.querySelector<HTMLAnchorElement>("a[data-op-literature]")!.click();
    assert.deepEqual({ ...posts.at(-1) }, { type: "open-literature-reference", reference: "Sahoo:2018lxl" });
    assert.ok(!statement.classList.contains("op-sf--editing"));
  });

  it("renders exact references in a passage and sends graph reveal without changing the inspected node", () => {
    const { dom, posts } = setup();
    const detail = JSON.parse(JSON.stringify(fixture.detail));
    detail.node.content = "Read [radiative data](node:FEYNMAN_RADIATIVE_DATA) and [missing](node:UNKNOWN).";
    detail.node.flag_reason = "Review [radiative data](node:FEYNMAN_RADIATIVE_DATA).";
    deliver(dom, {
      type: "node", detail, blame: fixture.blame, context: fixture.context,
      referenceLabels: ["FEYNMAN_RADIATIVE_DATA"],
    });
    const statement = dom.window.document.querySelector('[data-sf-id="node:RAYCHAUDHURI_NULL_CONGRUENCE:content"]')!;
    const link = statement.querySelector<HTMLAnchorElement>("a[data-op-reference]")!;
    assert.equal(link.dataset.opReference, "FEYNMAN_RADIATIVE_DATA");
    assert.ok(statement.textContent!.includes("[missing](node:UNKNOWN)"));
    assert.equal(
      dom.window.document.querySelector('[data-tex-flag-reason] a[data-op-reference]')?.textContent,
      "radiative data",
      "read-only inspector prose shares the reader",
    );
    link.click();
    assert.equal(dom.window.document.querySelector(".head h2")!.textContent!.toLowerCase().includes("raychaudhuri"), true);
    assert.deepEqual({ ...posts.at(-1) }, { type: "reveal-reference", label: "FEYNMAN_RADIATIVE_DATA" });
    assert.ok(!statement.classList.contains("op-sf--editing"));
  });

  it("boots with the ready handshake", () => {
    const { posts } = setup();
    // spread: posted objects come from the jsdom realm (foreign prototype)
    assert.deepEqual({ ...posts[0] }, { type: "ready" });
  });

  it("renders the humanized header, semantic chips, and the raw-label copy affordance", () => {
    const { dom } = setup();
    showFixture(dom);
    const title = dom.window.document.querySelector(".head h2")!.textContent!.toLowerCase();
    assert.ok(title.includes("raychaudhuri"));
    const chips = texts(dom, ".head .chips .chip");
    assert.ok(chips.some((c) => c === "verified"));
    assert.ok(chips.some((c) => c === "reviewed"));
    assert.ok(chips.some((c) => c.includes("⚑ flagged")));
    const copy = dom.window.document.querySelector<HTMLElement>(".label-row code.copy")!;
    assert.equal(copy.dataset.copy, LABEL);
  });

  it("carries the direct-flag repair flow with the downstream count", () => {
    const { dom } = setup();
    showFixture(dom);
    const flow = dom.window.document.querySelector(".flag-flow")!;
    // Blast radius, not a release count: clearing this tip frees only the
    // descendants still inheriting from it, so the copy says what the number
    // counts rather than what clearing it would achieve.
    assert.ok(flow.textContent!.includes("3 flagged nodes downstream"));
    assert.ok(flow.querySelector("#flagRepairToggle"));
    assert.ok(flow.querySelector("#autoNodeEditsToggle"));
    assert.ok(flow.querySelector('[data-action="clear-flag"]'));
    assert.ok(flow.textContent!.includes("Salvage"));
    assert.ok(flow.textContent!.includes("Discard"));
  });

  // Three project toggles on the card, and they no longer share a rule. The
  // two node-edit permissions carry the sentences the Settings rows carry, so
  // the copy is the same statement wherever the user meets it; the flag-clearing
  // row still reads the pair — stored leaf on the checkbox, effective value in
  // the copy — because the umbrella still delegates it without rewriting it.
  describe("the repair rows", () => {
    function repairRow(flags: Record<string, unknown>) {
      const { dom } = setup();
      deliver(dom, {
        type: "node",
        detail: fixture.detail,
        blame: fixture.blame,
        context: fixture.context,
        ...flags,
      });
      const doc = dom.window.document;
      return {
        flagRepairChecked: doc.querySelector<HTMLInputElement>("#flagRepairToggle")!.checked,
        autoNodeEditsChecked: doc.querySelector<HTMLInputElement>("#autoNodeEditsToggle")!.checked,
        flagClearChecked: doc.querySelector<HTMLInputElement>("#flagClearToggle")!.checked,
        text: doc.querySelector(".flag-flow")!.textContent!,
        // One row's own text, so an assertion about where a note is *not*
        // cannot be satisfied by its absence from the whole card.
        rowText: (toggleId: string) =>
          doc.querySelector<HTMLElement>(`#${toggleId}`)!.closest(".repair-row")!.textContent!,
        // The switch's own label, without the help sentence beside it.
        switchLabel: (toggleId: string) =>
          doc.querySelector<HTMLElement>(`#${toggleId}`)!.closest("label")!.textContent!.trim(),
      };
    }

    it("labels each switch as the Settings row for the same leaf is labelled", () => {
      const row = repairRow({ flagRepairMode: false, autoNodeEdits: false });
      assert.equal(row.switchLabel("flagRepairToggle"), "Flag repair mode");
      assert.equal(row.switchLabel("autoNodeEditsToggle"), "Allow agent node edits");
      assert.equal(row.switchLabel("flagClearToggle"), "Allow agent flag-clearing");
    });

    it("states what each permission allows, in the Settings rows' own words", () => {
      const row = repairRow({ flagRepairMode: false, autoNodeEdits: false });
      assert.ok(
        row.text.includes(
          "Allow agents to edit a flagged verified node while repairing it",
        ),
      );
      assert.ok(
        row.text.includes(
          "Allow agents to edit nodes directly, even verified nodes without a flag.",
        ),
      );
      // The same leaf gates an agent's deletions, so the row discloses that too.
      assert.ok(
        row.text.includes(
          "A repair delete removes the dependency from each dependent and adds an own flag to direct stable dependents that lack one.",
        ),
      );
      // The retired claim, false the moment auto_node_edits exists.
      assert.ok(!row.text.includes("verified nodes are read-only to agents"));
    });

    it("leaves the checkboxes on the leaf they edit", () => {
      const row = repairRow({
        flagRepairMode: false,
        autoNodeEdits: false,
        allowFlagClearing: false,
        allowFlagClearingEffective: true,
      });
      assert.equal(row.flagRepairChecked, false, "the checkbox shows the value it would write");
      assert.equal(row.autoNodeEditsChecked, false);
      assert.equal(row.flagClearChecked, false);
      assert.ok(row.text.includes("agents may clear own flags"));
    });

    it("reads the leaves plainly when nothing is delegating them", () => {
      const row = repairRow({
        flagRepairMode: true,
        autoNodeEdits: true,
        allowFlagClearing: false,
        allowFlagClearingEffective: false,
      });
      assert.equal(row.flagRepairChecked, true);
      assert.equal(row.autoNodeEditsChecked, true);
      assert.equal(row.flagClearChecked, false);
      assert.ok(row.text.includes("only you can clear a node’s own flag"));
    });

    it("falls back to the leaf when no effective value was sent", () => {
      const row = repairRow({ flagRepairMode: true, allowFlagClearing: true });
      assert.equal(row.flagRepairChecked, true);
      assert.ok(row.text.includes("agents may clear own flags"));
    });

    it("says so when full auto is granting agent node edits without setting them", () => {
      // The checkbox shows the stored leaf, because that is what a click
      // writes. Without the note the row would show an unchecked box beside
      // copy describing a permission agents already have, and the click would
      // set the leaf for real with nothing on screen changing.
      const row = repairRow({
        flagRepairMode: false,
        autoNodeEdits: false,
        autoNodeEditsEffective: true,
      });
      assert.equal(row.autoNodeEditsChecked, false, "the checkbox shows the value it would write");
      assert.ok(
        row.text.includes(
          "Full auto is granting this now; the checkbox flips the underlying setting.",
        ),
      );
    });

    it("does not say it of the leaf the umbrella does not cover", () => {
      // `flag_repair_mode` left the umbrella in stage 9a, so its stored value
      // is already what is in force. A note on that row would assert the very
      // relationship the stage removed — and it is what someone "fixing" the
      // asymmetry between these two rows would reach for first.
      const row = repairRow({
        flagRepairMode: false,
        autoNodeEdits: false,
        autoNodeEditsEffective: true,
      });
      const flagRepairRow = row.rowText("flagRepairToggle");
      assert.ok(
        flagRepairRow.includes("Allow agents to edit a flagged verified node"),
        "fixture stale: that is not the flag-repair row",
      );
      assert.ok(!flagRepairRow.includes("Full auto is granting this now"));
    });

    it("drops the note once the leaf is stored on", () => {
      const row = repairRow({
        flagRepairMode: false,
        autoNodeEdits: true,
        autoNodeEditsEffective: true,
      });
      assert.equal(row.autoNodeEditsChecked, true);
      assert.ok(!row.text.includes("Full auto is granting this now"));
    });

    it("posts each toggle on its own message type", () => {
      const { dom, posts } = setup();
      showFixture(dom);
      const doc = dom.window.document;
      for (const id of ["flagRepairToggle", "autoNodeEditsToggle"]) {
        const box = doc.querySelector<HTMLInputElement>(`#${id}`)!;
        box.checked = true;
        box.dispatchEvent(new dom.window.Event("change"));
      }
      const types = posts.map((p) => p.type);
      assert.ok(types.includes("toggle-flag-repair"));
      assert.ok(types.includes("toggle-auto-node-edits"));
    });
  });

  it("mounts every editable text as a smart-field — no hand-rolled save buttons", () => {
    const { dom } = setup();
    showFixture(dom);
    const ids = [...dom.window.document.querySelectorAll<HTMLElement>("[data-sf-mount]")].map(
      (el) => el.getAttribute("data-sf-id"),
    );
    assert.deepEqual(ids, [
      `node:${LABEL}:description`,
      `node:${LABEL}:content`,
      `node:${LABEL}:notes`,
      `ann:${LABEL}:7`,
      `ann:${LABEL}:9`,
    ]);
    for (const el of dom.window.document.querySelectorAll("[data-sf-mount]")) {
      assert.ok(el.childNodes.length > 0, "smart-field runtime should have mounted");
    }
    const buttonText = texts(dom, "button").join("|");
    assert.ok(!buttonText.includes("Save Notes"));
    assert.ok(!buttonText.match(/(^|\|)Update($|\|)/), "annotation Update buttons are retired");
    assert.equal(dom.window.document.querySelectorAll("[data-ann-delete]").length, 2);
    assert.ok(dom.window.document.querySelector('[data-action="add-annotation"]'));
  });

  // The inspector renders flag prose through the same tokenizer as the graph
  // workbench, so review feedback reads as written: markers style, math renders,
  // and neither pass reaches into the other.
  it("renders flag prose with the markdown-lite pass and TeX left to KaTeX", () => {
    const { dom } = setup();
    const flagged = structuredClone(fixture.detail);
    flagged.node.flag_reason = "the `sign` of **\\theta** is *wrong* in $\\sigma_{ab}$";
    showFixture(dom, flagged);
    const reason = dom.window.document.querySelector("[data-tex-flag-reason]")!;
    assert.equal(reason.querySelector("code.md-code")?.textContent, "sign");
    assert.equal(reason.querySelector("strong")?.textContent, "\\theta");
    assert.equal(reason.querySelector("em")?.textContent, "wrong");
    // KaTeX is absent in jsdom, so math degrades to its literal body — the
    // point is that the markdown pass never saw the `_` or the braces.
    assert.equal(reason.textContent, "the sign of \\theta is wrong in \\sigma_{ab}");
  });

  it("leaves markdown markers inside flag-prose math alone", () => {
    const { dom } = setup();
    const flagged = structuredClone(fixture.detail);
    flagged.node.flag_reason = "compare $a*b*c$ with `a*b*c`";
    showFixture(dom, flagged);
    const reason = dom.window.document.querySelector("[data-tex-flag-reason]")!;
    assert.equal(reason.querySelectorAll("em").length, 0);
    assert.equal(reason.querySelector("code.md-code")?.textContent, "a*b*c");
    assert.equal(reason.textContent, "compare a*b*c with a*b*c");
  });

  it("keeps a lone $ in flag prose literal", () => {
    const { dom } = setup();
    const flagged = structuredClone(fixture.detail);
    flagged.node.flag_reason = "the $ sign convention";
    showFixture(dom, flagged);
    assert.equal(
      dom.window.document.querySelector("[data-tex-flag-reason]")!.textContent,
      "the $ sign convention",
    );
  });

  it("keeps flag prose pre-wrapped, now that the renderer emits bare text nodes", () => {
    const css = nodeInspectorStyles();
    assert.match(css, /\[data-tex-flag-reason\][^}]*white-space: pre-wrap/);
    assert.match(css, /\[data-tex-clear-feedback\][^}]*white-space: pre-wrap/);
  });

  it("gates actions on node state", () => {
    const { dom } = setup();
    showFixture(dom);
    // verified + flagged: no lock, no review, flag reads as an update
    assert.equal(dom.window.document.querySelector('.action-row [data-action="lock"]'), null);
    assert.equal(dom.window.document.querySelector('[data-action="review"]'), null);
    assert.equal(
      dom.window.document.querySelector('.action-row [data-action="flag"]')!.textContent,
      "Update Flag",
    );

    const provisional = structuredClone(fixture.detail);
    provisional.node.status = "provisional";
    provisional.node.review_state = "unreviewed";
    provisional.node.flagged = false;
    showFixture(dom, provisional);
    assert.ok(dom.window.document.querySelector('[data-action="review"]'));
    assert.equal(dom.window.document.querySelector(".flag-flow"), null);
    assert.equal(dom.window.document.querySelector('.action-row [data-action="flag"]')!.textContent, "Flag");

    const lockable = structuredClone(fixture.detail);
    lockable.node.flagged = false;
    showFixture(dom, lockable);
    assert.ok(dom.window.document.querySelector('.action-row [data-action="lock"]'));
  });

  describe("the Delete action", () => {
    function deleteButton(dom: JSDOM): HTMLButtonElement | null {
      return dom.window.document.querySelector<HTMLButtonElement>('.action-row [data-action="delete-node"]');
    }

    it("is offered on a provisional and on a verified node, after Flag, as a danger button", () => {
      const { dom, posts } = setup();
      for (const status of ["verified", "provisional"]) {
        const detail = structuredClone(fixture.detail);
        detail.node.status = status;
        showFixture(dom, detail);
        const button = deleteButton(dom)!;
        assert.ok(button, `no Delete on a ${status} node`);
        assert.equal(button.textContent, "Delete…");
        assert.equal(button.getAttribute("title"), "Delete this node from the graph.");
        assert.ok(button.classList.contains("danger"));
        const actions = [...dom.window.document.querySelectorAll(".action-row > button")].map(
          (el) => el.getAttribute("data-action"),
        );
        assert.equal(actions.indexOf("delete-node"), actions.indexOf("flag") + 1);
        button.click();
        // The click names the node the page shows; the host refuses it for any other.
        assert.deepEqual({ ...posts.at(-1) }, { type: "delete-node", label: detail.node.label });
      }
    });

    it("is offered on a curated node, which carries its Stage's handle", () => {
      // Every product of a Stage carries the Stage's draft_handle in its
      // detail, so the gate is the node's status and not the handle.
      const { dom } = setup();
      const curated = structuredClone(fixture.detail);
      curated.draft_handle = "draft:STAGE";
      curated.draft_resolution_state = "resolved";
      showFixture(dom, curated);
      assert.ok(deleteButton(dom));
    });

    it("is not offered on a locked node, which shows Unlock, nor on a draft", () => {
      const { dom } = setup();
      const locked = structuredClone(fixture.detail);
      locked.node.status = "locked";
      locked.node.flagged = false;
      showFixture(dom, locked);
      assert.equal(deleteButton(dom), null);
      assert.ok(dom.window.document.querySelector('.action-row [data-action="unlock"]'));

      deliver(dom, {
        type: "node",
        detail: {
          node: { label: "draft:OPEN", status: "prenode", description: "d", content: "c" },
          draft_handle: "draft:OPEN",
          draft_resolution_state: "open",
        },
      });
      assert.equal(deleteButton(dom), null);

      deliver(dom, {
        type: "node",
        detail: { label: "draft:D", draft_handle: "draft:D", resolution_state: "resolved", description: "d", content: "c" },
      });
      assert.equal(deleteButton(dom), null);
    });
  });

  it("rests-on rows and supports chips navigate on click and ring the graph on hover", () => {
    const { dom, posts } = setup();
    showFixture(dom);
    const dep = dom.window.document.querySelector<HTMLElement>(".dep[data-nav]")!;
    dep.dispatchEvent(new dom.window.Event("mouseenter"));
    assert.deepEqual({ ...posts.at(-1) }, { type: "hover-node", label: "NULL_CONGRUENCE_KINEMATICS" });
    dep.dispatchEvent(new dom.window.Event("mouseleave"));
    assert.deepEqual({ ...posts.at(-1) }, { type: "hover-node", label: null });
    dep.click();
    assert.deepEqual({ ...posts.at(-1) }, { type: "navigate", label: "NULL_CONGRUENCE_KINEMATICS" });
    const supports = dom.window.document.querySelectorAll(".dep-chips .dep-chip[data-nav]");
    assert.equal(supports.length, 3);
  });

  it("surfaces the upstream scope: in-scope variables, standing assumptions, shadowing — all source-linked", () => {
    const { dom, posts } = setup();
    showFixture(dom);
    const vars = [...dom.window.document.querySelectorAll<HTMLElement>(".vars .var")];
    assert.equal(vars.length, 7);
    const kVector = vars.find((v) => v.textContent === "k^a")!;
    assert.equal(kVector.dataset.nav, "NULL_CONGRUENCE_KINEMATICS");
    kVector.dispatchEvent(new dom.window.Event("mouseenter"));
    assert.deepEqual({ ...posts.at(-1) }, { type: "hover-node", label: "NULL_CONGRUENCE_KINEMATICS" });
    const assumes = [...dom.window.document.querySelectorAll(".assume")];
    assert.equal(assumes.length, 2);
    assert.ok(assumes.some((a) => a.textContent!.includes("smooth Lorentzian manifold")));
    assert.ok(assumes.every((a) => a.querySelector(".dep-chip[data-nav]")));
    const shadow = dom.window.document.querySelector(".shadow")!;
    assert.ok(shadow.textContent!.includes("\\sigma_{ab}"));
    assert.equal(shadow.querySelector<HTMLElement>(".dep-chip")!.dataset.nav, "EXPANSION_SHEAR_TWIST_DECOMPOSITION");
    // the upstream environment sits under its own rail, apart from the node's own scope
    const rails = texts(dom, ".rail");
    assert.ok(rails.includes("Upstream Scope"));
    const content = dom.window.document.getElementById("content")!.textContent!;
    assert.ok(content.includes("adds assumptions"));
    assert.ok(content.includes("null geodesic congruence, affinely parametrized"));
  });

  it("renders paper references in the node's own scope, elided when it cites none (C53)", () => {
    const { dom } = setup();
    // the fixture node cites no papers → no row
    showFixture(dom);
    assert.ok(!dom.window.document.getElementById("content")!.textContent!.includes("paper references"));

    const cited = structuredClone(fixture.detail);
    cited.node.paper_references = [
      "Wald1984:main.tex:112:eq:raychaudhuri",
      "arXiv2301.00001:notes.tex:8",
    ];
    showFixture(dom, cited);
    const content = dom.window.document.getElementById("content")!.textContent!;
    assert.ok(content.includes("paper references"));
    assert.ok(content.includes("Wald1984:main.tex:112:eq:raychaudhuri"));
    assert.ok(content.includes("arXiv2301.00001:notes.tex:8"));
  });

  it("omits the upstream block when context is unavailable", () => {
    const { dom } = setup();
    deliver(dom, { type: "node", detail: fixture.detail, blame: fixture.blame, flagRepairMode: false });
    assert.equal(dom.window.document.querySelector(".vars"), null);
    assert.equal(dom.window.document.querySelector(".shadow"), null);
    assert.ok(!texts(dom, ".rail").includes("Upstream Scope"));
    // own scope still renders
    assert.ok(dom.window.document.getElementById("content")!.textContent!.includes("adds assumptions"));
  });

  it("shows change history newest-first with compact local timestamps", () => {
    const { dom } = setup();
    showFixture(dom);
    const ops = texts(dom, ".hist .op");
    assert.deepEqual(ops, ["flag", "verify", "review_pass", "update", "create"]);
    assert.match(texts(dom, ".hist .when")[0], /^2026-07-08 \d{2}:\d{2}$/);
  });

  it("says what a cascade did to the node shown in place of the field", () => {
    const row = (operation: string, payload: unknown, created_at: string) => ({
      operation, field: "flag_overlay", actor: "system", created_at,
      node_label_snapshot: "UPSTREAM",
      new_value: typeof payload === "string" ? payload : JSON.stringify(payload),
    });
    const me = { uid: "node-me", label: LABEL };
    const other = { uid: "node-other", label: "ANOTHER_NODE" };
    const { dom } = setup();
    showFixture(dom, {
      ...fixture.detail,
      change_history: [
        row("flag_cascade", { stamped: [other, me] }, "2026-07-01T10:00:00"),
        row("unflag_cascade", { cleared: [me], repointed: [other] }, "2026-07-02T10:00:00"),
        row("unflag_cascade", { cleared: [other], repointed: [me] }, "2026-07-03T10:00:00"),
        // the trigger's own row, and a row that names the node under a label it no longer has
        row("flag_cascade", { stamped: [other] }, "2026-07-04T10:00:00"),
        row("unflag_cascade", { cleared: [{ uid: "node-me", label: "ITS_OLD_LABEL" }], repointed: [] }, "2026-07-05T10:00:00"),
        row("unflag_cascade", "not json", "2026-07-06T10:00:00"),
        { operation: "update", field: "content", actor: "human", created_at: "2026-07-07T10:00:00" },
      ],
    });
    assert.deepEqual(texts(dom, ".hist .fld"), [
      "content",
      "flag_overlay",
      "flag_overlay",
      "flag_overlay",
      "flag re-pointed",
      "inherited flag cleared",
      "flag inherited",
    ]);
  });

  it("says what editing a verified node costs, in the cascade's own terms", () => {
    // The hint had claimed the edit re-flags everything downstream. It flags
    // nothing unless the node was already flagged, and the review-pass clearing
    // reaches the direct dependents only — the status demotion still walks the
    // whole cone, which is why the sentence names the review pass and not it.
    const { dom } = setup();
    showFixture(dom);
    const hints = texts(dom, ".hint");
    assert.ok(
      hints.some((h) =>
        h.includes(
          "Editing a verified node demotes it and clears the review pass of " +
            "everything that depends on it directly.",
        ),
      ),
    );
    assert.ok(!hints.some((h) => h.includes("re-flags everything downstream")));
  });

  describe("the demoted row", () => {
    // `status` records when a node left `verified` and who moved it, never why;
    // the why rides the `unverify` change-log row, and this is the only surface
    // that shows it. The values are the store's own three reason strings.
    function demotedTo(changes: any[]) {
      return {
        ...fixture.detail,
        node: { ...fixture.detail.node, status: "provisional", review_state: "unreviewed" },
        change_history: changes,
      };
    }

    function trustPairs(dom: JSDOM): string[] {
      const keys = texts(dom, ".kv .k");
      const values = texts(dom, ".kv .v");
      return keys.map((k, i) => k + "=" + values[i]);
    }

    it("names what took the node's status away", () => {
      const { dom } = setup();
      showFixture(dom, demotedTo([
        { operation: "unverify", reason: "substantive edit: content, description", created_at: "2026-07-08T10:00:00" },
      ]));
      assert.ok(trustPairs(dom).includes("demoted=substantive edit: content, description"));
    });

    it("carries a cascade reason as written, naming the upstream", () => {
      const { dom } = setup();
      showFixture(dom, demotedTo([
        { operation: "unverify", reason: "upstream no longer verified: BIANCHI_SECOND", created_at: "2026-07-08T10:00:00" },
      ]));
      assert.ok(trustPairs(dom).includes("demoted=upstream no longer verified: BIANCHI_SECOND"));
    });

    it("omits itself when the row carries no reason", () => {
      // Every `unverify` row written before the reason existed is NULL, which
      // on any existing project is most of them. A missing line reads as "no
      // reason recorded"; a worded fallback would assert what was never captured.
      const { dom } = setup();
      showFixture(dom, demotedTo([
        { operation: "unverify", reason: null, created_at: "2026-07-08T10:00:00" },
      ]));
      assert.ok(!texts(dom, ".kv .k").includes("demoted"));
    });

    it("reads the most recent demotion, not the most recent one with a reason", () => {
      // An older demotion's reason does not explain the current status.
      const { dom } = setup();
      showFixture(dom, demotedTo([
        { operation: "unverify", reason: "substantive edit: content", created_at: "2026-07-02T10:00:00" },
        { operation: "verify", reason: null, created_at: "2026-07-05T10:00:00" },
        { operation: "unverify", reason: null, created_at: "2026-07-08T10:00:00" },
      ]));
      assert.ok(!texts(dom, ".kv .k").includes("demoted"));
    });

    it("stays off a node that is not provisional", () => {
      const { dom } = setup();
      showFixture(dom, {
        ...fixture.detail,
        change_history: [
          { operation: "unverify", reason: "substantive edit: content", created_at: "2026-07-02T10:00:00" },
        ],
      });
      assert.equal(fixture.detail.node.status, "verified");
      assert.ok(!texts(dom, ".kv .k").includes("demoted"));
    });
  });

  it("drops empty attribution rows instead of rendering placeholders", () => {
    const { dom } = setup();
    showFixture(dom);
    const kv = texts(dom, ".kv .k, .kv .v").join("|");
    assert.ok(kv.includes("Researcher (VS Code)"));
    assert.ok(!kv.includes("-|"), "absent attribution values are omitted, not dashed");
    // last_modified has no model/turn — those keys appear once (from created) only
    assert.equal(texts(dom, ".kv .k").filter((k) => k === "model").length, 1);
    assert.equal(texts(dom, ".kv .k").filter((k) => k === "turn").length, 1);
  });

  it("renders the empty state with the jump affordance", () => {
    const { dom } = setup();
    deliver(dom, { type: "empty" });
    const content = dom.window.document.getElementById("content")!;
    assert.ok(content.textContent!.includes("Select a node"));
    assert.ok(content.querySelector("#label-input"));
  });

  it("styles carry the shared token palette and the workbench grammar", () => {
    const css = nodeInspectorStyles();
    for (const hook of [
      "--ok",
      "--warm",
      "--bad",
      "--pin-hi",
      "--propose",
      ".chip",
      ".rail",
      ".dep",
      ".flag-flow",
      ".proposal-flow",
    ]) {
      assert.ok(css.includes(hook), `styles should define ${hook}`);
    }
  });

  // The proposal box sits where the flag card does and in the same idiom: what
  // is pending, and a link out. The diff belongs to one surface only.
  describe("the proposed-edits box", () => {
    function withProposals(proposals: unknown[]) {
      const { dom, posts } = setup();
      deliver(dom, {
        type: "node",
        detail: fixture.detail,
        blame: fixture.blame,
        context: fixture.context,
        flagRepairMode: fixture.flagRepairMode,
        proposals,
      });
      return { dom, posts, doc: dom.window.document };
    }

    const proposal = (over: Record<string, unknown> = {}) => ({
      id: 4,
      subject: LABEL,
      proposer: "Curator",
      rationale: "The factor of 4 is dropped.\nSecond line, not shown.",
      ...over,
    });

    it("is absent when nothing is proposed", () => {
      const { doc } = withProposals([]);
      assert.equal(doc.querySelector(".proposal-flow"), null);
    });

    it("is absent on a host that sends no proposals at all", () => {
      const { dom } = setup();
      showFixture(dom);
      assert.equal(dom.window.document.querySelector(".proposal-flow"), null);
    });

    it("chips each proposal with its proposer and the first line of the rationale", () => {
      const { doc } = withProposals([proposal(), proposal({ id: 5, proposer: "Analyst" })]);
      const box = doc.querySelector(".proposal-flow")!;
      assert.equal(box.querySelector(".rail")!.textContent, "Proposed Edits");
      assert.deepEqual(
        [...box.querySelectorAll(".chip.propose")].map((el) => el.textContent),
        ["Curator — The factor of 4 is dropped.", "Analyst — The factor of 4 is dropped."],
      );
    });

    it("names the count on the link and never inlines the diff", () => {
      const { doc } = withProposals([proposal(), proposal({ id: 5 })]);
      const box = doc.querySelector(".proposal-flow")!;
      assert.equal(
        box.querySelector("[data-open-proposal]")!.textContent,
        "Review 2 proposed edits →",
      );
      assert.equal(box.querySelector("pre"), null, "the diff lives on the proposal panel");
    });

    it("says so when a proposal carries no rationale", () => {
      const { doc } = withProposals([proposal({ rationale: "" })]);
      assert.match(doc.querySelector(".chip.propose")!.textContent!, /no rationale given/);
    });

    it("hands the panel the proposal the link names", () => {
      const { doc, posts } = withProposals([proposal({ id: 42 })]);
      posts.length = 0;
      doc.querySelector<HTMLElement>("[data-open-proposal]")!.click();
      assert.deepEqual({ ...posts[0] }, { type: "open-proposal", proposalId: 42 });
    });

    it("stands beside the flag card rather than replacing it", () => {
      const { doc } = withProposals([proposal()]);
      assert.ok(doc.querySelector(".flag-flow"), "the fixture node is flagged");
      assert.ok(doc.querySelector(".proposal-flow"), "and also proposed against");
    });
  });
});

// The suite above deliberately runs without `window.katex` and asserts the
// literal degrade. These cases are about what a surface renders, so they stand
// a KaTeX stand-in up first.
describe("node inspector prose surfaces", () => {
  function setupRendering() {
    const dom = new JSDOM(
      '<!doctype html><html><body class="vscode-dark"><div id="content"></div></body></html>',
      { runScripts: "outside-only" },
    );
    (dom.window as any).acquireVsCodeApi = () => ({ postMessage: () => undefined });
    installSmartFieldRuntime(dom);
    installKatexStub(dom);
    dom.window.eval(nodeInspectorClientScript());
    return dom;
  }

  it("renders a draft's resolution note and keeps markup in it literal", () => {
    const dom = setupRendering();
    deliver(dom, {
      type: "node",
      detail: {
        draft_handle: "draft:D",
        label: "draft:D",
        resolution_note: "folded into $E = mc^2$; <b>not bold</b>",
      },
      blame: null,
      context: null,
      flagRepairMode: false,
    });
    const note = dom.window.document.querySelector("[data-tex-resolution]")!;
    assert.deepEqual(mathSources(note), ["E = mc^2"]);
    assert.equal(note.querySelector("b"), null);
    assert.match(note.textContent!, /<b>not bold<\/b>/);
  });

  it("renders a proposal-rationale preview and leaves its title plain text", () => {
    const dom = setupRendering();
    deliver(dom, {
      type: "node",
      detail: fixture.detail,
      blame: fixture.blame,
      context: fixture.context,
      flagRepairMode: fixture.flagRepairMode,
      proposals: [{ id: 4, subject: LABEL, proposer: "Curator", rationale: "the $g_{\\mu\\nu}$ sign\nsecond line" }],
    });
    const chip = dom.window.document.querySelector<HTMLElement>(".chip.propose")!;
    assert.deepEqual(mathSources(chip), ["g_{\\mu\\nu}"]);
    // The title is a plain-text tooltip; it carries the source, unrendered.
    assert.equal(chip.title, "Curator — the $g_{\\mu\\nu}$ sign");
  });

  it("renders the upstream assumptions and keeps their source chips", () => {
    const dom = setupRendering();
    deliver(dom, {
      type: "node",
      detail: fixture.detail,
      blame: fixture.blame,
      context: { cumulative_variables: {}, cumulative_assumptions: { "the $\\Lambda$ term is positive": ["UPSTREAM_A"] }, shadowing_warnings: [] },
      flagRepairMode: fixture.flagRepairMode,
    });
    const assume = dom.window.document.querySelector(".assume")!;
    assert.deepEqual(mathSources(assume), ["\\Lambda"]);
    assert.equal(assume.querySelectorAll(".dep-chip").length, 1);
  });

  /** The value cell of the scope row whose key reads `key`. */
  function scopeRow(dom: JSDOM, key: string): Element {
    const keyCell = [...dom.window.document.querySelectorAll(".kv .k")].find((k) => k.textContent === key)!;
    return keyCell.nextElementSibling!;
  }

  it("renders the node's own variables and assumptions", () => {
    const dom = setupRendering();
    const detail = structuredClone(fixture.detail);
    detail.node.variables_introduced = ["$b_\\sigma$", "$p_j$"];
    detail.node.variables_used = ["$\\tilde R$", "K_3", "<b>x</b>"];
    detail.node.assumptions = ["$w_1(y)$ nowhere vanishing", "a massless $\\phi$"];
    deliver(dom, { type: "node", detail, blame: fixture.blame, context: null, flagRepairMode: false });
    assert.deepEqual(mathSources(scopeRow(dom, "introduces")), ["b_\\sigma", "p_j"]);
    // A name written without delimiters stays as written, and markup stays literal.
    const uses = scopeRow(dom, "uses");
    assert.deepEqual(mathSources(uses), ["\\tilde R"]);
    assert.equal(uses.textContent, "\\tilde R, K_3, <b>x</b>");
    assert.equal(uses.querySelector("b"), null);
    const assumptions = [...scopeRow(dom, "adds assumptions").querySelectorAll(".own-assume")];
    assert.deepEqual(assumptions.map((a) => mathSources(a)), [["w_1(y)"], ["\\phi"]]);
  });

  it("renders the in-scope and shadowed variables and keeps their links", () => {
    const dom = setupRendering();
    deliver(dom, {
      type: "node",
      detail: fixture.detail,
      blame: fixture.blame,
      context: {
        cumulative_variables: { "$k^a$": ["NULL_CONGRUENCE_KINEMATICS"] },
        cumulative_assumptions: {},
        shadowing_warnings: [{ variable: "$\\sigma_{ab}$", upstream_sources: ["EXPANSION_SHEAR_TWIST_DECOMPOSITION"] }],
      },
      flagRepairMode: fixture.flagRepairMode,
    });
    const variable = dom.window.document.querySelector<HTMLElement>(".vars .var")!;
    assert.deepEqual(mathSources(variable), ["k^a"]);
    assert.equal(variable.dataset.nav, "NULL_CONGRUENCE_KINEMATICS");
    const shadow = dom.window.document.querySelector(".shadow")!;
    assert.deepEqual(mathSources(shadow), ["\\sigma_{ab}"]);
    assert.equal(shadow.querySelector<HTMLElement>(".dep-chip")!.dataset.nav, "EXPANSION_SHEAR_TWIST_DECOMPOSITION");
  });
});

describe("the tag control", () => {
  const doc = (dom: JSDOM) => dom.window.document;
  const tagInput = (dom: JSDOM) => doc(dom).querySelector<HTMLInputElement>("#tag-input");
  const removers = (dom: JSDOM) => [...doc(dom).querySelectorAll<HTMLButtonElement>("[data-tag-remove]")];
  const options = (dom: JSDOM) => [...doc(dom).querySelectorAll<HTMLOptionElement>("#tag-options option")].map((o) => o.value);
  const title = (dom: JSDOM) => doc(dom).querySelector(".head h2")!.textContent!;

  function withNode(over: Record<string, unknown> = {}, extra: Record<string, unknown> = {}) {
    const detail = structuredClone(fixture.detail);
    Object.assign(detail.node, over);
    return { detail, ...extra };
  }

  function show(dom: JSDOM, over: Record<string, unknown> = {}, extra: Record<string, unknown> = {}): void {
    const { detail, ...rest } = withNode(over, extra);
    deliver(dom, { type: "node", detail, blame: fixture.blame, context: fixture.context, ...rest });
  }

  function type(dom: JSDOM, text: string): HTMLInputElement {
    const input = tagInput(dom)!;
    input.focus();
    input.value = text;
    input.dispatchEvent(new dom.window.Event("input"));
    return input;
  }

  function enter(dom: JSDOM, init: Record<string, unknown> = {}): void {
    tagInput(dom)!.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true, ...init }));
  }

  /** The elements between the Scope & Tags rail and the next rail. */
  function scopeSection(dom: JSDOM): Element[] {
    const rail = [...doc(dom).querySelectorAll(".rail")].find((el) => el.textContent === "Scope & Tags")!;
    const out: Element[] = [];
    for (let el = rail.nextElementSibling; el && !el.classList.contains("rail"); el = el.nextElementSibling) out.push(el);
    return out;
  }

  it("is on a provisional, a verified and a locked node, and on a node a draft produced", () => {
    const { dom } = setup();
    for (const status of ["provisional", "verified", "locked"]) {
      show(dom, { status, flagged: false });
      const input = tagInput(dom);
      assert.ok(input, `no tag input on a ${status} node`);
      assert.equal(input.getAttribute("placeholder"), "Add a tag…");
      assert.equal(input.getAttribute("aria-label"), "Add a tag…");
      assert.equal(removers(dom).length, 3, `each chip of a ${status} node removes`);
      for (const button of removers(dom)) {
        assert.equal(button.getAttribute("title"), "Remove this tag");
        assert.equal(button.getAttribute("aria-label"), "Remove this tag");
        assert.equal(button.textContent, "×");
      }
    }
    // Every product of a Stage carries the Stage's draft_handle in its detail.
    const curated = structuredClone(fixture.detail);
    curated.draft_handle = "draft:STAGE";
    curated.draft_resolution_state = "resolved";
    showFixture(dom, curated);
    assert.ok(tagInput(dom), "a node a draft produced has the control");
    assert.equal(removers(dom).length, 3);
  });

  it("is on no draft, an open draft's prenode nor a draft's bare record", () => {
    const { dom } = setup();
    deliver(dom, {
      type: "node",
      detail: {
        node: { label: "draft:OPEN", status: "prenode", description: "d", content: "c", tags: ["t"] },
        draft_handle: "draft:OPEN",
        draft_resolution_state: "open",
      },
    });
    assert.equal(tagInput(dom), null);
    assert.deepEqual(removers(dom), []);
    deliver(dom, {
      type: "node",
      detail: { label: "draft:D", draft_handle: "draft:D", resolution_state: "resolved", description: "d", content: "c", tags: ["t"] },
    });
    assert.equal(tagInput(dom), null);
    assert.deepEqual(removers(dom), []);
  });

  it("stands on a node with no tag, with no \"Nothing recorded.\" beside it", () => {
    const { dom } = setup();
    show(dom, { tags: [], variables_introduced: [], variables_used: [], assumptions: [], paper_references: [] });
    const section = scopeSection(dom);
    assert.ok(section.some((el) => el.querySelector("#tag-input")), "the input is in Scope & Tags");
    assert.ok(!section.some((el) => el.textContent === "Nothing recorded."));
  });

  it("fills the input's list from its message, the page not redrawn", () => {
    const { dom } = setup();
    showFixture(dom);
    const head = doc(dom).querySelector(".head");
    const input = type(dom, "par");
    deliver(dom, { type: "offered-tags", tags: ["alpha", "beta"] });
    assert.deepEqual(options(dom), ["alpha", "beta"]);
    assert.equal(doc(dom).querySelector(".head"), head, "the page is the same page");
    assert.equal(tagInput(dom), input);
    assert.equal(input.value, "par");
  });

  it("puts a list sent before the first page on that page", () => {
    const { dom } = setup();
    deliver(dom, { type: "offered-tags", tags: ["alpha", "TTbar"] });
    showFixture(dom);
    assert.deepEqual(options(dom), ["alpha", "TTbar"]);
    // And the list stays on every later page.
    show(dom, { description: "redrawn" });
    assert.deepEqual(options(dom), ["alpha", "TTbar"]);
  });

  it("sends one add-tag on Enter with the page's label, a comma splitting the tags", () => {
    const { dom, posts } = setup();
    showFixture(dom);
    type(dom, " a, b ,a,, ");
    const before = posts.length;
    enter(dom);
    // Through JSON: the posted array comes from the jsdom realm.
    assert.deepEqual(JSON.parse(JSON.stringify(posts.slice(before))), [
      { type: "add-tag", label: LABEL, tags: ["a", "b"] },
    ]);
    assert.equal(tagInput(dom)!.value, " a, b ,a,, ", "the text stays until the edit is answered");
  });

  it("sends nothing for a blank input, nor while a composition is under way", () => {
    const { dom, posts } = setup();
    showFixture(dom);
    const before = posts.length;
    type(dom, " , ,");
    enter(dom);
    assert.equal(tagInput(dom)!.value, " , ,", "the input is left as it is");
    type(dom, "composing");
    enter(dom, { isComposing: true });
    assert.deepEqual(posts.slice(before), []);
  });

  it("sends one remove-tag from a chip's button", () => {
    const { dom, posts } = setup();
    showFixture(dom);
    const before = posts.length;
    removers(dom).find((button) => button.getAttribute("data-tag-remove") === "focusing")!.click();
    assert.deepEqual(posts.slice(before).map((post) => ({ ...post })), [
      { type: "remove-tag", label: LABEL, tag: "focusing" },
    ]);
  });

  it("shows the added chip on the edit's answer, the input empty and focused", () => {
    const { dom } = setup();
    showFixture(dom);
    type(dom, "lensing");
    enter(dom);
    tagInput(dom)!.blur();
    show(dom, { tags: ["GR", "congruence", "focusing", "lensing"] }, { tagEditAnswer: true });
    assert.ok(removers(dom).some((button) => button.getAttribute("data-tag-remove") === "lensing"));
    assert.equal(tagInput(dom)!.value, "");
    assert.equal(doc(dom).activeElement, tagInput(dom));
  });

  it("after a refused add keeps the text, and leaves the focus where the user left it", () => {
    // The daemon refuses the add: no message answers it. A later, unrelated
    // `node` message for the same node keeps what the user typed.
    const { dom } = setup();
    showFixture(dom);
    type(dom, "refused");
    enter(dom);
    show(dom, { description: "an agent's write elsewhere" });
    assert.equal(tagInput(dom)!.value, "refused");
    assert.equal(doc(dom).activeElement, tagInput(dom), "the focus stays in the input it was in");

    type(dom, "refused again");
    enter(dom);
    doc(dom).querySelector<HTMLTextAreaElement>("#new-annotation")!.focus();
    show(dom, { description: "another write" });
    assert.equal(tagInput(dom)!.value, "refused again");
    assert.notEqual(doc(dom).activeElement, tagInput(dom), "the input claims no focus the user took elsewhere");
  });

  it("keeps the text, caret and focus across a message for the node shown, and drops them for another node", () => {
    const { dom } = setup();
    showFixture(dom);
    const input = type(dom, "half-typed");
    input.setSelectionRange(4, 4);
    show(dom, { description: "redrawn" });
    const kept = tagInput(dom)!;
    assert.notEqual(kept, input, "the page was redrawn");
    assert.equal(kept.value, "half-typed");
    assert.equal(doc(dom).activeElement, kept);
    assert.equal(kept.selectionStart, 4);
    assert.equal(kept.selectionEnd, 4);

    show(dom, { label: "OTHER_NODE" });
    assert.ok(title(dom).toLowerCase().includes("other"), "the other node is shown");
    assert.equal(tagInput(dom)!.value, "");
  });

  it("still skips a message while a smart field is in edit", () => {
    const { dom } = setup();
    showFixture(dom);
    const before = title(dom);
    doc(dom).querySelector<HTMLElement>(`[data-sf-id="node:${LABEL}:description"] .op-sf-view`)!.click();
    show(dom, { label: "OTHER_NODE" });
    assert.equal(title(dom), before, "the field in edit is not clobbered");
  });

  it("writes a tag as text wherever it is written", () => {
    const { dom, posts } = setup();
    const tag = `a"><b id="x">&'</b>`;
    deliver(dom, { type: "offered-tags", tags: [tag] });
    show(dom, { tags: [tag] });
    assert.equal(doc(dom).getElementById("x"), null, "no element is made");
    assert.deepEqual(texts(dom, ".tag-chip .tag-text"), [tag]);
    assert.deepEqual(options(dom), [tag]);
    const before = posts.length;
    removers(dom)[0].click();
    assert.deepEqual(posts.slice(before).map((post) => ({ ...post })), [{ type: "remove-tag", label: LABEL, tag }]);
    deliver(dom, { type: "offered-tags", tags: [tag, "plain"] });
    assert.equal(doc(dom).getElementById("x"), null);
    assert.deepEqual(options(dom), [tag, "plain"]);
  });

  it("wraps a long tag in its chip", () => {
    assert.match(nodeInspectorStyles(), /\.tag-chip[^}]*overflow-wrap: anywhere/);
    // `.chip` is nowrap, so the tag chip has to undo it to wrap at all.
    assert.match(nodeInspectorStyles(), /\.chip\.tag-chip[^}]*white-space: normal/);
  });

  describe("the edit's answer", () => {
    /** The marked `node` message that answers an edit; the chips do not matter here. */
    const answer = (dom: JSDOM) => show(dom, { description: "answered" }, { tagEditAnswer: true });

    it("to a remove keeps the text typed, and puts the focus in the input", () => {
      const { dom } = setup();
      showFixture(dom);
      type(dom, "half");
      removers(dom).find((button) => button.getAttribute("data-tag-remove") === "focusing")!.click();
      tagInput(dom)!.blur();
      answer(dom);
      assert.equal(tagInput(dom)!.value, "half");
      assert.equal(doc(dom).activeElement, tagInput(dom));
    });

    it("to an add takes off the text sent and keeps what was typed on after it", () => {
      const { dom } = setup();
      showFixture(dom);
      type(dom, "alpha");
      enter(dom);
      type(dom, "alphagam");
      answer(dom);
      assert.equal(tagInput(dom)!.value, "gam");
      assert.equal(doc(dom).activeElement, tagInput(dom));
    });

    it("to an add whose text was left as it was empties the input", () => {
      const { dom } = setup();
      showFixture(dom);
      type(dom, "alpha");
      enter(dom);
      answer(dom);
      assert.equal(tagInput(dom)!.value, "");
      assert.equal(doc(dom).activeElement, tagInput(dom));
    });

    it("to an add whose text was changed since keeps the new text", () => {
      const { dom } = setup();
      showFixture(dom);
      type(dom, "alpha");
      enter(dom);
      type(dom, "beta");
      answer(dom);
      assert.equal(tagInput(dom)!.value, "beta");
    });

    it("to a remove after a refused add keeps the refused text", () => {
      const { dom } = setup();
      showFixture(dom);
      type(dom, "foo");
      enter(dom);
      // No message answers the refused add; the user then removes a tag.
      removers(dom).find((button) => button.getAttribute("data-tag-remove") === "focusing")!.click();
      answer(dom);
      assert.equal(tagInput(dom)!.value, "foo");
    });
  });

  it("sends nothing on a key other than Enter, and lets the key through", () => {
    const { dom, posts } = setup();
    showFixture(dom);
    type(dom, "alpha");
    const before = posts.length;
    for (const key of ["a", ",", " ", "Tab"]) {
      const event = new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
      tagInput(dom)!.dispatchEvent(event);
      assert.equal(event.defaultPrevented, false, key);
    }
    assert.deepEqual(posts.slice(before), []);
  });

  it("sends a tag with a space in it as one tag", () => {
    const { dom, posts } = setup();
    showFixture(dom);
    type(dom, "gauge invariance");
    const before = posts.length;
    enter(dom);
    assert.deepEqual(JSON.parse(JSON.stringify(posts.slice(before))), [
      { type: "add-tag", label: LABEL, tags: ["gauge invariance"] },
    ]);
  });
});

describe("the flag hand-off line", () => {
  it("writes the provider's prefix before the guide's name, and the name alone where none is known", () => {
    const { dom } = setup();
    for (const [prefix, line] of [["$", "$openphysics-resolve-flag"], ["@", "@openphysics-resolve-flag"], ["", "openphysics-resolve-flag"]]) {
      deliver(dom, { type: "node", detail: fixture.detail, blame: fixture.blame, context: fixture.context, skillPrefix: prefix });
      assert.deepEqual(texts(dom, ".handoff .invoke"), [line]);
    }
  });
});

describe("a draft's Critic verdicts", () => {
  const AT = "2026-11-28T14:05:00Z";
  const CRITIC = "calculator-critic";
  const COMPOSED = "calculator-critic--coder-critic";

  /** The inspector's own form of a stored time, built here from the same time. */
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

  function draftDetail(verdicts: unknown, label = "draft:INTEGRAL"): Record<string, unknown> {
    const detail: Record<string, unknown> = {
      node: { label, status: "prenode", description: "A plan", content: "I(s)", dependencies: [], tags: [] },
      draft_handle: label, draft_resolution_state: "open",
      dependency_details: [], dependent_details: [], annotations: [], provenance: [], change_history: [],
    };
    if (verdicts !== undefined) detail.critic_verdicts = verdicts;
    return detail;
  }

  function setupVerdicts() {
    const dom = new JSDOM('<!doctype html><html><body class="vscode-dark"><div id="content"></div></body></html>', {
      runScripts: "outside-only",
    });
    (dom.window as any).acquireVsCodeApi = () => ({ postMessage: () => undefined });
    installSmartFieldRuntime(dom);
    installKatexStub(dom);
    dom.window.eval(nodeInspectorClientScript());
    return dom;
  }

  function show(dom: JSDOM, verdicts: unknown, extra: Record<string, unknown> = {}, label?: string): void {
    deliver(dom, { type: "node", detail: draftDetail(verdicts, label), blame: null, context: null, ...extra });
  }

  function groups(dom: JSDOM): HTMLElement[] {
    return [...dom.window.document.querySelectorAll<HTMLElement>('#content [role="group"]')];
  }

  function lineTexts(group: Element): string[] {
    return [...group.querySelectorAll(":scope > p")].map((el) => el.textContent ?? "");
  }

  function rails(dom: JSDOM): string[] {
    return texts(dom, ".rail");
  }

  /** Open a fold as a user does: the attribute and the event it fires. */
  function openFold(dom: JSDOM, fold: HTMLDetailsElement): void {
    fold.open = true;
    fold.dispatchEvent(new dom.window.Event("toggle"));
  }

  function folds(group: Element): HTMLDetailsElement[] {
    return [...group.querySelectorAll<HTMLDetailsElement>("details")];
  }

  it("draws a verdict that applies as its standing and its words, approved or not", () => {
    const dom = setupVerdicts();
    const date = localMinute(AT);
    for (const [row, line] of [
      [verdict({ verdict: "NOISSUE", approved: true }), `Approved: no issues (${CRITIC}, round 1, ${date})`],
      [verdict({ verdict: "SERIOUS", approved: false }), `Not approved: serious issue(s) (${CRITIC}, round 1, ${date})`],
    ] as const) {
      show(dom, [row]);
      const [group] = groups(dom);
      assert.equal(groups(dom).length, 1);
      assert.equal(group.getAttribute("aria-label"), line);
      assert.deepEqual(lineTexts(group), [line]);
      assert.ok(folds(group).every((fold) => !fold.open), "folds start closed");
      assert.ok(!group.textContent!.includes("no longer applies"));
      assert.equal(group.querySelector(".muted"), null);
      assert.ok(!group.classList.contains("verdict-lapsed"));
    }
  });

  it("puts each of the five verdicts in words, prints no code and colours no line by its word", () => {
    const dom = setupVerdicts();
    const codes = ["FATAL", "SERIOUS", "WARNING", "MINOR", "NOISSUE"];
    show(dom, codes.map((code, index) => verdict({ verdict: code, round: 5 - index, critic_role_set: `critic-${index}` })));
    const lines = groups(dom).map((group) => lineTexts(group)[0]);
    assert.deepEqual(lines.map((line) => line.replace(/ \(.*$/, "")), [
      "Not approved: fatal issue(s)",
      "Not approved: serious issue(s)",
      "Not approved: warning(s)",
      "Not approved: minor issue(s)",
      "Not approved: no issues",
    ]);
    const block = groups(dom).map((group) => group.textContent).join(" ");
    for (const code of codes) assert.ok(!block.includes(code), code);
    const classes = groups(dom).map((group) => `${group.className}|${group.querySelector("p")!.className}|${group.querySelector("p")!.getAttribute("style")}`);
    assert.equal(new Set(classes).size, 1, "every line is drawn alike, whatever its word");
    for (const group of groups(dom)) {
      assert.equal(group.querySelector(".ok, .bad, .warm, .chip"), null);
    }
  });

  it("boxes the latest verdict where it applies no longer, its line opening with its words and no standing", () => {
    const dom = setupVerdicts();
    const date = localMinute(AT);
    for (const [code, approved, words] of [["NOISSUE", true, "No issues"], ["SERIOUS", false, "Serious issue(s)"]] as const) {
      show(dom, [verdict({ verdict: code, approved: false, counts: false, changed_since: ["content"] })]);
      const [group] = groups(dom);
      const line = `${words} (${CRITIC}, round 1, ${date})`;
      assert.ok(group.classList.contains("verdict-lapsed"), `${code}: the box`);
      assert.ok(!group.classList.contains("flag-flow"), "not the flag's box");
      assert.equal(group.getAttribute("aria-label"), line);
      assert.deepEqual(lineTexts(group), [
        "⧗ Latest verdict, no longer applies",
        line,
        "Changed since the verdict: Statement",
      ]);
      const [label, own, changed] = [...group.querySelectorAll(":scope > p")];
      assert.ok(!label.classList.contains("muted"), "the label in the foreground");
      assert.ok(own.classList.contains("muted") && changed.classList.contains("muted"));
      assert.ok(!/approved/i.test(group.textContent!), `${code} (cast ${approved ? "approving" : "objecting"}) carries no standing`);
    }
    assert.match(nodeInspectorStyles(), /\.verdict-lapsed \{ border: 1px dashed var\(--vscode-panel-border\)/);
  });

  it("shows the lapsed verdict beside an older one that applies, and two that apply, in the order served", () => {
    const dom = setupVerdicts();
    show(dom, [
      verdict({ critic_role_set: COMPOSED, round: 2, counts: false, changed_since: [] }),
      verdict({ critic_role_set: CRITIC, round: 1, verdict: "NOISSUE", approved: true }),
    ]);
    const [lapsed, applies] = groups(dom);
    assert.ok(lapsed.classList.contains("verdict-lapsed"));
    assert.match(lapsed.getAttribute("aria-label")!, new RegExp(`^Serious issue\\(s\\) \\(${COMPOSED}, round 2,`));
    assert.ok(!applies.classList.contains("verdict-lapsed"));
    assert.match(applies.getAttribute("aria-label")!, new RegExp(`^Approved: no issues \\(${CRITIC}, round 1,`));

    show(dom, [
      verdict({ critic_role_set: COMPOSED, round: 2, verdict: "MINOR" }),
      verdict({ critic_role_set: CRITIC, round: 1, verdict: "NOISSUE", approved: true }),
    ]);
    assert.deepEqual(groups(dom).map((group) => group.getAttribute("aria-label")!.replace(/ \(.*$/, "")), [
      "Not approved: minor issue(s)",
      "Approved: no issues",
    ]);
    assert.equal(dom.window.document.querySelector(".verdict-lapsed"), null);
  });

  it("prints a stored round 0 as round 0", () => {
    const dom = setupVerdicts();
    show(dom, [verdict({ round: 0 })]);
    assert.match(lineTexts(groups(dom)[0])[0], new RegExp(`\\(${CRITIC}, round 0, `));
  });

  it("stands after the proposals' block and above the Description", () => {
    const dom = setupVerdicts();
    show(dom, [verdict()], { proposals: [{ id: 7, proposer: "calculator", rationale: "tidy", subject: "draft:INTEGRAL" }] });
    const content = dom.window.document.getElementById("content")!;
    const order = [...content.querySelectorAll(".proposal-flow, .rail, [role='group']")]
      .filter((el) => !el.closest(".proposal-flow") || el.classList.contains("proposal-flow"))
      .map((el) => el.classList.contains("proposal-flow") ? "proposals" : el.getAttribute("role") === "group" ? "verdict" : el.textContent);
    assert.deepEqual(order.slice(0, 4), ["proposals", "Critic Verdict", "verdict", "Description"]);
  });

  it("draws no block for an empty list, an absent key, or a draft's bare record", () => {
    const dom = setupVerdicts();
    for (const verdicts of [[], undefined]) {
      show(dom, verdicts);
      assert.ok(!rails(dom).includes("Critic Verdict"));
      assert.deepEqual(groups(dom), []);
    }
    deliver(dom, { type: "node", detail: {
      label: "draft:D", draft_handle: "draft:D", resolution_state: "resolved",
      description: "Retained plan", content: "Retained statement", target_labels: ["A", "B"],
    } });
    assert.ok(!rails(dom).includes("Critic Verdict"));
  });

  it("names what changed by the inspector's headings, in the order served, and nothing where nothing is recorded", () => {
    const dom = setupVerdicts();
    show(dom, [verdict({ counts: false, changed_since: [] })]);
    assert.equal(lineTexts(groups(dom)[0]).length, 2, "no line of what changed");
    show(dom, [verdict({ counts: false, changed_since: [
      "paper_references", "content", "dependencies", "description", "dependency LEMMA_A", "dependency draft:LEMMA_B",
    ] })]);
    assert.equal(
      lineTexts(groups(dom)[0])[2],
      "Changed since the verdict: paper references, Statement, Rests On, Description, dependency Lemma a, dependency Lemma b",
    );
  });

  it("dates a verdict in the inspector's local form, under a zone that is not UTC", () => {
    const zone = process.env.TZ;
    process.env.TZ = "America/New_York";
    try {
      const expected = localMinute(AT);
      assert.notEqual(expected, "2026-11-28 14:05", "the zone is not UTC");
      const dom = setupVerdicts();
      show(dom, [verdict()]);
      assert.equal(lineTexts(groups(dom)[0])[0], `Not approved: serious issue(s) (${CRITIC}, round 1, ${expected})`);
    } finally {
      if (zone === undefined) delete process.env.TZ;
      else process.env.TZ = zone;
    }
  });

  it("reads the feedback as prose: TeX typeset, code and markup as text, line breaks kept, a lone $ as written", () => {
    const dom = setupVerdicts();
    show(dom, [verdict({ feedback: "The `sign` of $\\theta$ is <b>wrong</b>,\nsee below.\n\nThe run costs $5 per node." })]);
    const feedback = dom.window.document.querySelector<HTMLElement>("[data-tex-verdict-feedback]")!;
    assert.deepEqual(mathSources(feedback), ["\\theta"]);
    assert.equal(feedback.querySelector("code.md-code")?.textContent, "sign");
    assert.equal(feedback.querySelector("b"), null);
    assert.equal(feedback.querySelectorAll("p").length, 2);
    assert.ok(feedback.textContent!.includes("<b>wrong</b>,\nsee below."), feedback.textContent!);
    assert.ok(feedback.textContent!.includes("The run costs $5 per node."));
  });

  it("draws a suggested diff in a pre, its lines kept and its math typeset, a lone $ as written", () => {
    const dom = setupVerdicts();
    show(dom, [verdict({ suggested_diff: "- a line\n- the $x^2$ term\n+ costs $5" })]);
    const diff = dom.window.document.querySelector<HTMLElement>("[data-tex-verdict-diff]")!;
    assert.equal(diff.tagName, "PRE");
    assert.equal(diff.querySelector("ul, li, p"), null);
    assert.deepEqual(mathSources(diff), ["x^2"]);
    assert.equal(diff.textContent, "- a line\n- the x^2 term\n+ costs $5");
  });

  it("has no Suggested diff fold for a verdict without one", () => {
    const dom = setupVerdicts();
    show(dom, [verdict({ suggested_diff: null })]);
    assert.deepEqual(folds(groups(dom)[0]).map((fold) => fold.querySelector("summary")!.textContent), ["Feedback"]);
    show(dom, [verdict({ suggested_diff: "+ x" })]);
    assert.deepEqual(folds(groups(dom)[0]).map((fold) => fold.querySelector("summary")!.textContent), ["Feedback", "Suggested diff"]);
  });

  it("keeps an open fold open across a redraw of the same verdicts, that fold alone, until another subject", () => {
    const dom = setupVerdicts();
    const first = verdict({ critic_role_set: CRITIC, round: 1, suggested_diff: "+ a" });
    const beside = verdict({ critic_role_set: COMPOSED, round: 1, suggested_diff: "+ b" });
    show(dom, [first, beside]);
    openFold(dom, folds(groups(dom)[0])[0]);

    show(dom, [first, beside]);
    const [own, other] = groups(dom);
    assert.equal(folds(own)[0].open, true, "the open fold is put back");
    assert.equal(folds(own)[1].open, false, "the verdict's other fold stays closed");
    assert.equal(folds(other)[0].open, false, "the same fold of another Critic's verdict stays closed");

    show(dom, [verdict({ critic_role_set: CRITIC, round: 2, suggested_diff: "+ a" }), beside]);
    assert.equal(folds(groups(dom)[0])[0].open, false, "a later round's verdict of the same Critic arrives closed");

    show(dom, [first, beside]);
    assert.equal(folds(groups(dom)[0])[0].open, true);
    show(dom, [first, beside], {}, "draft:OTHER");
    assert.ok(groups(dom).every((group) => folds(group).every((fold) => !fold.open)), "another subject starts closed");
    show(dom, [first, beside]);
    assert.ok(groups(dom).every((group) => folds(group).every((fold) => !fold.open)));
  });
  it("hands a feedback's markup in a Critic's key and in what changed to the page as text", () => {
    const dom = setupVerdicts();
    const key = 'a"><img src=x onerror=1>&co';
    show(dom, [
      verdict({ critic_role_set: key, round: 2, counts: false, changed_since: ['<b>x</b> & "q"', "dependency <i>LEMMA</i>"] }),
      verdict({ critic_role_set: key, round: 1, verdict: "NOISSUE", approved: true }),
    ]);
    const content = dom.window.document.getElementById("content")!;
    assert.equal(content.querySelector("img, b, i"), null, "nothing served is injected");
    const [lapsed, applies] = groups(dom);
    const date = localMinute(AT);
    assert.equal(lapsed.getAttribute("aria-label"), `Serious issue(s) (${key}, round 2, ${date})`);
    assert.deepEqual(lineTexts(lapsed).slice(1), [
      `Serious issue(s) (${key}, round 2, ${date})`,
      'Changed since the verdict: <b>x</b> & "q", dependency <i>lemma</i>',
    ]);
    assert.equal(applies.getAttribute("aria-label"), `Approved: no issues (${key}, round 1, ${date})`);
    assert.deepEqual(lineTexts(applies), [`Approved: no issues (${key}, round 1, ${date})`]);
  });

  it("forgets the folds' subject on the empty page", () => {
    const dom = setupVerdicts();
    show(dom, [verdict()]);
    openFold(dom, folds(groups(dom)[0])[0]);
    deliver(dom, { type: "empty" });
    show(dom, [verdict()]);
    assert.equal(folds(groups(dom)[0])[0].open, false);
  });

  it("draws nothing for a list that holds no verdict", () => {
    const dom = setupVerdicts();
    show(dom, [1, null, "x"]);
    assert.ok(!rails(dom).includes("Critic Verdict"));
    assert.deepEqual(groups(dom), []);
  });
});

describe("agent prose in the page as the panel builds it", () => {
  /** The panel's page: its stylesheets in the panel's order, the inspector's
   *  script over the shipped smart-field runtime. */
  function panelPage() {
    const dom = new JSDOM(
      `<!doctype html><html><head><style>${nodeInspectorStyles()}${smartFieldStyles()}</style></head>` +
        '<body><div id="content"></div></body></html>',
      { runScripts: "outside-only" },
    );
    (dom.window as any).acquireVsCodeApi = () => ({ postMessage: () => undefined });
    installSmartFieldRuntime(dom);
    dom.window.eval(nodeInspectorClientScript());
    return dom;
  }

  function whiteSpace(dom: JSDOM, selector: string): string {
    const el = dom.window.document.querySelector<HTMLElement>(selector);
    assert.ok(el, selector);
    assert.ok(el.textContent!.includes("\n"), `${selector} holds the line break`);
    return dom.window.getComputedStyle(el).whiteSpace;
  }

  it("keeps a single line break in a verdict's feedback, a flag's reason and a clearing's feedback", () => {
    const dom = panelPage();
    deliver(dom, { type: "node", detail: {
      node: { label: "draft:PLAN", status: "prenode", description: "A plan", content: "I(s)", tags: [] },
      draft_handle: "draft:PLAN", draft_resolution_state: "open",
      critic_verdicts: [{
        critic_role_set: "calculator-critic", round: 0, verdict: "SERIOUS", feedback: "Check the sign.\nCheck the factor.",
        suggested_diff: null, created_at: "2026-11-28T14:05:00Z", counts: true, approved: false,
      }],
    } });
    assert.ok(dom.window.document.querySelector("[data-tex-verdict-feedback]")!.classList.contains("op-reader"));
    assert.equal(whiteSpace(dom, "[data-tex-verdict-feedback]"), "pre-wrap");

    const flagged = structuredClone(fixture.detail);
    flagged.node.flag_reason = "The sign is wrong.\nSee the factor.";
    flagged.clear_suggestion_judgment = { verdict: "MINOR", feedback: "Fine now.\nThe factor is right.", role_set: "critic" };
    deliver(dom, { type: "node", detail: flagged, blame: fixture.blame, context: fixture.context });
    assert.equal(whiteSpace(dom, "[data-tex-flag-reason]"), "pre-wrap");
    assert.equal(whiteSpace(dom, "[data-tex-clear-feedback]"), "pre-wrap");
  });
});
