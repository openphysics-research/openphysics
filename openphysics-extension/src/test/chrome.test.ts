import { strict as assert } from "node:assert";
import { describe, it } from "node:test";
import { JSDOM } from "jsdom";

import { GraphChromeOptions, createGraphChrome } from "../webview/graph/chrome";

function setup(options: Partial<GraphChromeOptions> = {}) {
  const dom = new JSDOM("<body><div id='host'></div><button id='outside'>outside</button></body>", {
    pretendToBeVisual: true,
  });
  const globals = globalThis as Record<string, unknown>;
  const previous = new Map<string, unknown>();
  const assign = (key: string, value: unknown): void => {
    previous.set(key, globals[key]);
    Object.defineProperty(globals, key, { configurable: true, writable: true, value });
  };
  assign("window", dom.window);
  assign("document", dom.window.document);
  assign("HTMLElement", dom.window.HTMLElement);
  assign("HTMLCanvasElement", dom.window.HTMLCanvasElement);
  assign("Node", dom.window.Node);

  const host = dom.window.document.getElementById("host") as unknown as HTMLElement;
  const chrome = createGraphChrome(host, {
    minimapWidth: 150,
    minimapHeight: 170,
    ...options,
  });
  const restore = (): void => {
    chrome.destroy();
    for (const [key, value] of previous) {
      if (value === undefined) delete globals[key];
      else Object.defineProperty(globals, key, { configurable: true, writable: true, value });
    }
    dom.window.close();
  };
  return { dom, host, chrome, restore };
}

function normalizedText(element: Element): string {
  return (element.textContent ?? "").replace(/\s+/g, " ").trim();
}

function setViewportSize(host: HTMLElement, width: number, height: number): void {
  Object.defineProperties(host, {
    clientWidth: { configurable: true, value: width },
    clientHeight: { configurable: true, value: height },
  });
}

describe("graph chrome controls help", () => {
  it("starts closed with accessible controls, responsive placement, and the complete interaction copy", () => {
    const { host, chrome, restore } = setup();
    try {
      const toggle = host.querySelector<HTMLButtonElement>("[aria-controls='graph-controls-help']")!;
      const help = host.querySelector<HTMLElement>("#graph-controls-help")!;
      const style = host.querySelector("style")!;
      assert.equal(toggle.textContent, "Controls");
      assert.equal(toggle.getAttribute("aria-expanded"), "false");
      assert.equal(toggle.getAttribute("aria-haspopup"), "dialog");
      assert.equal(help.hidden, true);
      assert.equal(help.getAttribute("role"), "dialog");
      assert.equal(help.getAttribute("aria-modal"), "false");
      assert.equal(help.getAttribute("aria-labelledby"), "graph-controls-help-title");
      assert.equal(chrome.isHelpOpen(), false);
      assert.match(style.textContent ?? "", /left: 168px/);
      assert.match(style.textContent ?? "", /data-narrow-canvas="true"/);
      assert.match(style.textContent ?? "", /var\(--graph-reader-right, 0px\)/);
      assert.match(style.textContent ?? "", /var\(--graph-reader-bottom, 0px\)/);
      assert.doesNotMatch(style.textContent ?? "", /@media \(max-width: 559px\)/);

      const text = normalizedText(help);
      for (const expected of [
        "Hover node: emphasize direct connections; use Dependencies/Dependents to switch direction",
        "Click node: select it and open its passage",
        "Click Goal / Stage surface: open its details",
        "Drag anywhere on the graph: pan, including from nodes and structures",
        "Wheel/trackpad: zoom at the cursor; click the minimap to jump",
        "Recompute layout: request a fresh arrangement; the current view stays while it runs, items may move",
        "Clear selection / click empty canvas: clear selection; keep the reader open",
        "Shift-click: add/remove a node from the selection; keep the reader open",
        "Shift-drag: box-select nodes",
        "Ctrl/⌘-click another node: show every dependency route to the selection",
        "Ctrl/⌘+C: copy selected node labels to the clipboard",
        "/: find nodes, Stages, and Goals; arrows preview without moving the camera, Enter opens one",
        "Outline: browse Goals, Stages, and nodes in layout order",
        "Uncurated: list open prenodes, including unplaced ones",
        "N: next frontier node",
        "F: next flagged node",
        "0: fit graph",
        "Esc: close Find/Outline; otherwise clear comparison, then selection",
        "Reader Back / Forward: restore the passage, reading position, and camera",
        "Auto / Right / Bottom: choose adaptive, right-side, or bottom docking",
        "Inline reference: locate its subject while keeping the current passage",
        "Reader dependency/member: hover to highlight; click to navigate",
      ]) {
        assert.ok(text.includes(expected), `missing help copy: ${expected}`);
      }
      assert.equal(help.querySelectorAll("h3").length, 4);
      assert.ok(help.querySelectorAll("kbd").length >= 9);
    } finally {
      restore();
    }
  });

  it("keeps minimap and help inside the remaining canvas and changes narrow mode by canvas width", () => {
    const { host, chrome, restore } = setup();
    try {
      setViewportSize(host, 900, 700);
      chrome.setViewportInsets({ right: 360 });
      const root = host.querySelector<HTMLElement>(".graph-chrome")!;
      const help = host.querySelector<HTMLElement>(".graph-controls-help")!;
      assert.equal(root.dataset.narrowCanvas, "true", "the remaining canvas is 540px after the reader inset");
      assert.equal(help.dataset.narrowCanvas, "true");
      assert.equal(root.style.getPropertyValue("--graph-reader-right"), "360px");
      assert.equal(help.style.getPropertyValue("--graph-reader-right"), "360px");
      assert.equal(chrome.minimap.style.maxWidth, "520px");
      assert.equal(chrome.minimap.style.maxHeight, "656px");

      chrome.setViewportInsets({ right: 0 });
      assert.equal(help.dataset.narrowCanvas, "false", "a wide remaining canvas keeps the normal help placement");
      assert.equal(help.style.getPropertyValue("--graph-reader-right"), "0px");

      setViewportSize(host, 520, 700);
      chrome.setViewportInsets({ right: 0 });
      assert.equal(help.dataset.narrowCanvas, "true", "a viewport resize updates narrow mode with unchanged insets");
    } finally {
      restore();
    }
  });

  it("raises the chrome and controls help above a bottom reader", () => {
    const { host, chrome, restore } = setup({ minimapCollapsed: true });
    try {
      setViewportSize(host, 900, 700);
      chrome.setViewportInsets({ right: 40, bottom: 220 });
      const root = host.querySelector<HTMLElement>(".graph-chrome")!;
      const help = host.querySelector<HTMLElement>(".graph-controls-help")!;
      assert.equal(root.style.getPropertyValue("--graph-reader-bottom"), "220px");
      assert.equal(help.style.getPropertyValue("--graph-reader-bottom"), "220px");
      const style = host.querySelector("style")!.textContent ?? "";
      assert.match(style, /bottom: calc\(10px \+ var\(--graph-reader-bottom, 0px\)\)/);
      assert.match(style, /bottom: calc\(38px \+ var\(--graph-reader-bottom, 0px\)\)/);
      assert.match(style, /max-height: max\(0px, calc\(100% - 48px - var\(--graph-reader-bottom, 0px\)\)\)/);
    } finally {
      restore();
    }
  });

  it("skips DOM updates when the viewport and insets have not changed", () => {
    const { host, chrome, restore } = setup();
    try {
      setViewportSize(host, 900, 700);
      const root = host.querySelector<HTMLElement>(".graph-chrome")!;
      const help = host.querySelector<HTMLElement>(".graph-controls-help")!;
      let writes = 0;
      for (const element of [root, help]) {
        const original = element.style.setProperty.bind(element.style);
        element.style.setProperty = ((...args: Parameters<CSSStyleDeclaration["setProperty"]>) => {
          writes += 1;
          original(...args);
        }) as CSSStyleDeclaration["setProperty"];
      }

      chrome.setViewportInsets({ right: 180, bottom: 220 });
      const firstWrites = writes;
      assert.ok(firstWrites > 0);
      chrome.setViewportInsets({ right: 180, bottom: 220 });
      assert.equal(writes, firstWrites);
    } finally {
      restore();
    }
  });

  it("toggles, closes with Escape or its close button, and restores focus", () => {
    const { dom, host, chrome, restore } = setup();
    try {
      const toggle = host.querySelector<HTMLButtonElement>("[aria-controls='graph-controls-help']")!;
      const help = host.querySelector<HTMLElement>("#graph-controls-help")!;
      const close = help.querySelector<HTMLButtonElement>(".graph-controls-help-close")!;

      toggle.click();
      assert.equal(chrome.isHelpOpen(), true);
      assert.equal(help.hidden, false);
      assert.equal(toggle.getAttribute("aria-expanded"), "true");
      assert.equal(dom.window.document.activeElement, close);

      const escape = new dom.window.KeyboardEvent("keydown", {
        bubbles: true,
        cancelable: true,
        key: "Escape",
      });
      dom.window.document.dispatchEvent(escape);
      assert.equal(escape.defaultPrevented, true);
      assert.equal(chrome.isHelpOpen(), false);
      assert.equal(help.hidden, true);
      assert.equal(toggle.getAttribute("aria-expanded"), "false");
      assert.equal(dom.window.document.activeElement, toggle);

      toggle.click();
      close.click();
      assert.equal(chrome.isHelpOpen(), false);
      assert.equal(dom.window.document.activeElement, toggle);
    } finally {
      restore();
    }
  });

  it("closes on an outside pointer action without suppressing that action", () => {
    const { dom, host, chrome, restore } = setup();
    try {
      host.querySelector<HTMLButtonElement>("[aria-controls='graph-controls-help']")!.click();
      let outsideActions = 0;
      const outside = dom.window.document.getElementById("outside")!;
      outside.addEventListener("pointerdown", () => { outsideActions += 1; });
      outside.dispatchEvent(new dom.window.Event("pointerdown", { bubbles: true, cancelable: true }));
      assert.equal(chrome.isHelpOpen(), false);
      assert.equal(outsideActions, 1);
    } finally {
      restore();
    }
  });

  it("isolates pointer, wheel, and keyboard events inside the help from document handlers", () => {
    const { dom, host, restore } = setup();
    try {
      const toggle = host.querySelector<HTMLButtonElement>("[aria-controls='graph-controls-help']")!;
      const help = host.querySelector<HTMLElement>("#graph-controls-help")!;
      toggle.click();
      const row = help.querySelector<HTMLElement>(".graph-controls-help-row")!;
      const seen: string[] = [];
      for (const type of ["click", "pointerdown", "wheel", "keydown"]) {
        dom.window.document.addEventListener(type, () => seen.push(type));
      }
      row.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
      row.dispatchEvent(new dom.window.Event("pointerdown", { bubbles: true }));
      row.dispatchEvent(new dom.window.WheelEvent("wheel", { bubbles: true }));
      row.dispatchEvent(new dom.window.KeyboardEvent("keydown", { bubbles: true, key: "n" }));
      assert.deepEqual(seen, []);
    } finally {
      restore();
    }
  });

  it("preserves minimap collapse callbacks and redraws only when the map is shown", () => {
    const toggles: boolean[] = [];
    let shown = 0;
    const { host, chrome, restore } = setup({
      minimapCollapsed: true,
      onMinimapToggle: (collapsed) => toggles.push(collapsed),
      onMinimapShown: () => { shown += 1; },
    });
    try {
      const root = host.querySelector<HTMLElement>(".graph-chrome")!;
      const mapToggle = host.querySelector<HTMLButtonElement>(".graph-chrome-controls button")!;
      assert.equal(chrome.minimap.hidden, true);
      assert.equal(chrome.isMinimapCollapsed(), true);
      assert.equal(root.dataset.minimapCollapsed, "true");
      assert.equal(mapToggle.textContent, "Map ▸");
      assert.equal(mapToggle.getAttribute("aria-label"), "Show minimap");
      assert.equal(mapToggle.getAttribute("aria-controls"), "graph-minimap");
      assert.equal(mapToggle.getAttribute("aria-expanded"), "false");

      mapToggle.click();
      assert.equal(chrome.minimap.hidden, false);
      assert.equal(chrome.isMinimapCollapsed(), false);
      assert.equal(mapToggle.textContent, "Map ▾");
      assert.equal(mapToggle.getAttribute("aria-label"), "Hide minimap");
      assert.equal(mapToggle.getAttribute("aria-expanded"), "true");
      assert.deepEqual(toggles, [false]);
      assert.equal(shown, 1);

      mapToggle.click();
      assert.equal(chrome.isMinimapCollapsed(), true);
      assert.deepEqual(toggles, [false, true]);
      assert.equal(shown, 1);
    } finally {
      restore();
    }
  });

  it("removes every owned element and document listener on destroy", () => {
    const { dom, host, chrome, restore } = setup();
    const toggle = host.querySelector<HTMLButtonElement>("[aria-controls='graph-controls-help']")!;
    toggle.click();
    assert.equal(chrome.isHelpOpen(), true);
    chrome.destroy();
    assert.equal(host.children.length, 0);
    assert.doesNotThrow(() => {
      dom.window.document.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape" }));
      dom.window.document.dispatchEvent(new dom.window.Event("pointerdown", { bubbles: true }));
    });
    assert.equal(chrome.isHelpOpen(), true, "destroy removed the document close listeners");
    // The shared cleanup is idempotent because removing detached nodes is safe.
    restore();
  });
});
