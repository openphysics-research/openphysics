import test from "node:test";
import assert from "node:assert/strict";
import {
  BUILD_UPON_EXPLANATION,
  listRowClientScript,
  listRowStyles,
} from "../listRowView";

test("client runtime parses and registers window.OPListRow", () => {
  const script = listRowClientScript();
  const win: Record<string, any> = {};
  // `new Function` parses the script — catching any template-literal escaping
  // bug that would produce invalid JS. Calling it runs the IIFE, which only
  // touches `window` at the top level; the builders reach for `document` and
  // are not invoked here.
  const factory = new Function("window", script);
  factory(win);
  assert.equal(typeof win.OPListRow, "object");
  for (const fn of ["buildSwitch", "buildCaption", "wireExpand"]) {
    assert.equal(typeof win.OPListRow[fn], "function", `OPListRow.${fn} should be a function`);
  }
});

test("styles expose the hooks the runtime and panels toggle", () => {
  const css = listRowStyles();
  for (const hook of [
    ".op-list-caption",
    ".op-row",
    ".op-row-toggle",
    ".op-row-head",
    ".op-row-chevron",
    ".op-row-hover-actions",
    ".op-row-detail",
    ".op-row-status",
    ".op-row-error",
    ".op-row-progress",
    ".op-switch",
    '.op-switch[aria-checked="false"] .op-switch-off',
    '.op-switch[aria-checked="true"] .op-switch-on',
    ".op-info",
  ]) {
    assert.ok(css.includes(hook), `styles should define ${hook}`);
  }
  // The expand state class the runtime toggles.
  assert.ok(css.includes(".op-row.expanded"));
  // The unchecked selector must contrast with its track. VS Code commonly
  // assigns the same color to input-background and secondaryBackground, so
  // using input-background for the track makes the selected off segment
  // disappear even though it remains in the DOM.
  assert.match(css, /\.op-switch \{[\s\S]*?background: transparent;/);
});

test("both selected stances have layout-neutral ordinary and forced-colors cues", () => {
  const css = listRowStyles();
  const selectedOff = '.op-switch[aria-checked="false"] .op-switch-off';
  const selectedOn = '.op-switch[aria-checked="true"] .op-switch-on';

  for (const selector of [selectedOff, selectedOn]) {
    assert.ok(css.includes(selector), `styles should define ${selector}`);
    assert.ok(
      css.includes(`${selector},`) || css.includes(`${selector} {`),
      `${selector} should be an explicit selected-state rule`,
    );
  }

  // The state cue is independent of the selected background and stays inside
  // the existing segment box; both selected sides use the same contract.
  assert.match(css, /font-weight: 600;/);
  assert.match(css, /box-shadow: inset 0 0 0 1px var\(--vscode-contrastActiveBorder, currentColor\);/);
  assert.match(css, /\.op-switch-off::after[\s\S]*?border: 1px solid var\(--vscode-contrastActiveBorder, currentColor\);/);
  assert.match(css, /\.op-switch-on::after[\s\S]*?border: 1px solid var\(--vscode-contrastActiveBorder, currentColor\);/);
  assert.match(css, /@media \(forced-colors: active\)/);
  assert.match(css, /outline: 1px solid currentColor;/);

  // Toggling changes only state selectors; the fixed switch border and
  // segment padding remain on their base rules, avoiding layout shift.
  assert.match(css, /\.op-switch \{[\s\S]*?border: 1px solid[\s\S]*?padding: 1px;/);
  assert.match(css, /\.op-switch \.op-switch-seg \{[\s\S]*?padding: 3px 8px;/);
});

test("the shared switch keeps both aria states and segment hooks for Literature and Wizard", () => {
  const script = listRowClientScript();
  const win: Record<string, any> = {};
  const document = {
    createElement(tag: string) {
      const attrs = new Map<string, string>();
      const children: any[] = [];
      return {
        tagName: tag.toUpperCase(),
        className: "",
        textContent: "",
        title: "",
        children,
        setAttribute(name: string, value: string) { attrs.set(name, value); },
        getAttribute(name: string) { return attrs.get(name) ?? null; },
        appendChild(child: any) { children.push(child); },
        addEventListener() {},
      };
    },
  };
  const factory = new Function("window", "document", script);
  factory(win, document);

  const off = win.OPListRow.buildSwitch({ checked: false });
  const on = win.OPListRow.buildSwitch({ checked: true });
  assert.equal(off.getAttribute("role"), "switch");
  assert.equal(off.getAttribute("aria-checked"), "false");
  assert.equal(on.getAttribute("aria-checked"), "true");
  assert.equal(off.children[0].className, "op-switch-seg op-switch-off");
  assert.equal(off.children[1].className, "op-switch-seg op-switch-on");
  assert.equal(on.children[0].className, "op-switch-seg op-switch-off");
  assert.equal(on.children[1].className, "op-switch-seg op-switch-on");
});

test("detail lines keep the line breaks their text was written with", () => {
  // Relevance notes and other detail text are stored with their own newlines;
  // the default white-space collapses them and runs the paragraphs together.
  assert.match(
    listRowStyles(),
    /\.op-row-detail \.op-detail-line \{[^}]*white-space: pre-wrap;/
  );
});

test("the shared build-upon copy stays attribute- and script-safe", () => {
  // Both panels interpolate this constant into an HTML title attribute
  // (escaped) and into inline scripts via JSON.stringify with `<` hardening;
  // the copy itself must not need more than that.
  assert.ok(BUILD_UPON_EXPLANATION.length > 0);
  assert.ok(!BUILD_UPON_EXPLANATION.includes('"'));
  assert.ok(!BUILD_UPON_EXPLANATION.includes("<"));
});
