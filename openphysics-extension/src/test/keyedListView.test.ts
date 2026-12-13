import test from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";
import {
  planKeyedReconcile,
  keyedListClientScript,
  keyedListStyles,
} from "../keyedListView";

test("planKeyedReconcile reports a no-op when the key order is unchanged", () => {
  const plan = planKeyedReconcile(["a", "b", "c"], ["a", "b", "c"]);
  assert.deepEqual(plan.removed, []);
  assert.deepEqual(plan.added, []);
  assert.deepEqual(plan.finalOrder, ["a", "b", "c"]);
  assert.equal(plan.reordered, false);
});

test("planKeyedReconcile classifies inserts and removals by key", () => {
  const plan = planKeyedReconcile(["a", "b", "c"], ["a", "c", "d"]);
  assert.deepEqual(plan.removed, ["b"]);
  assert.deepEqual(plan.added, ["d"]);
  assert.deepEqual(plan.finalOrder, ["a", "c", "d"]);
  // a, c keep their relative order (a before c) — removing b is not a reorder.
  assert.equal(plan.reordered, false);
});

test("planKeyedReconcile flags a reorder only when survivors swap relative order", () => {
  // pure swap of survivors
  assert.equal(planKeyedReconcile(["a", "b"], ["b", "a"]).reordered, true);
  // an insert in the middle does not reorder the survivors a,b
  assert.equal(planKeyedReconcile(["a", "b"], ["a", "x", "b"]).reordered, false);
  // a new top-tier row arriving above existing rows keeps survivor order
  assert.equal(planKeyedReconcile(["b", "c"], ["a", "b", "c"]).reordered, false);
});

test("planKeyedReconcile handles empty <-> populated transitions", () => {
  assert.deepEqual(planKeyedReconcile([], ["a", "b"]).added, ["a", "b"]);
  assert.deepEqual(planKeyedReconcile(["a", "b"], []).removed, ["a", "b"]);
  assert.equal(planKeyedReconcile([], []).reordered, false);
});

test("the client runtime exposes OPKeyedList.render keyed on data-key", () => {
  const script = keyedListClientScript();
  assert.match(script, /window\.OPKeyedList/);
  assert.match(script, /function render\(container, items, opts\)/);
  assert.match(script, /data-key/);
  // patch-in-place guard: only swap innerHTML when the html actually changed
  assert.match(script, /__opHtml !== item\.html/);
  // reconcile affordances the styles target
  assert.match(script, /op-flash/);
  assert.match(script, /op-leave/);
  assert.match(script, /data-leaving/);
});

test("the styles define the remove-fade affordance (insert-flash is the shared animation)", () => {
  const styles = keyedListStyles();
  assert.match(styles, /\.op-leave/);
  assert.match(styles, /opacity/);
  // The insert-flash reuses the shared `.op-flash` animation from baseStyles, so
  // the keyed-list styles must not redefine it (a second, colliding mechanism).
  assert.doesNotMatch(styles, /\.op-flash/);
});

// ---- the onMount contract -----------------------------------------------------

/** Run the shipped client runtime in a jsdom realm, exactly as the panel's
 *  `<script nonce>` does, and hand back the container it renders into. */
function mountKeyedList(): { win: any; container: HTMLElement; close(): void } {
  const dom = new JSDOM("<!doctype html><div id='list'></div>", { runScripts: "outside-only" });
  dom.window.eval(keyedListClientScript());
  return {
    win: dom.window as unknown as any,
    container: dom.window.document.getElementById("list") as unknown as HTMLElement,
    close: () => dom.window.close(),
  };
}

test("onMount runs for inserted rows, is skipped on an identical re-render, and runs again when the html changes", () => {
  const { win, container, close } = mountKeyedList();
  try {
    const mounts: string[] = [];
    const opts = { onMount: (_el: unknown, item: { id: string }) => mounts.push(item.id) };

    win.OPKeyedList.render(container, [{ id: "a", html: "<span>one</span>" }], opts);
    assert.deepEqual(mounts, ["a"]);

    // Identical re-render: the reconcile touches nothing, so nothing re-mounts.
    win.OPKeyedList.render(container, [{ id: "a", html: "<span>one</span>" }], opts);
    assert.deepEqual(mounts, ["a"]);

    // Changed html on the same key: the row is re-filled, so it mounts again.
    win.OPKeyedList.render(container, [{ id: "a", html: "<span>two</span>" }], opts);
    assert.deepEqual(mounts, ["a", "a"]);
  } finally {
    close();
  }
});

test("onMount receives the row element and only the rows this render touched", () => {
  const { win, container, close } = mountKeyedList();
  try {
    const seen: Array<[string, string]> = [];
    const opts = {
      onMount: (el: HTMLElement, item: { id: string }) => seen.push([item.id, el.getAttribute("data-key")!]),
    };
    win.OPKeyedList.render(
      container,
      [{ id: "a", html: "a1" }, { id: "b", html: "b1" }],
      opts,
    );
    assert.deepEqual(seen, [["a", "a"], ["b", "b"]]);

    seen.length = 0;
    // `a` is unchanged, `b` changed, `c` is new.
    win.OPKeyedList.render(
      container,
      [{ id: "a", html: "a1" }, { id: "b", html: "b2" }, { id: "c", html: "c1" }],
      opts,
    );
    assert.deepEqual(seen, [["b", "b"], ["c", "c"]]);
  } finally {
    close();
  }
});

test("a render with no onMount reconciles as before", () => {
  const { win, container, close } = mountKeyedList();
  try {
    win.OPKeyedList.render(container, [{ id: "a", html: "a1" }], {});
    assert.equal(container.children.length, 1);
    win.OPKeyedList.render(container, [{ id: "a", html: "a2" }, { id: "b", html: "b1" }]);
    assert.equal(container.children.length, 2);
    assert.equal(container.children[0].innerHTML, "a2");
  } finally {
    close();
  }
});
