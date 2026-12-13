/**
 * Keyed-list reconciliation — the shared delta-render helper.
 *
 * The attention inbox and activity pulse both render a live list that
 * the daemon refetches wholesale on an SSE bump, yet whose individual rows are
 * stable-keyed (`attention.id`, `change_id`). A naive `container.innerHTML = …`
 * rebuild on every bump resets scroll, drops selection/focus, and re-flashes
 * every row — wasteful under a streaming feed and exactly the "new event flash"
 * the pulse's refine-on-arrival must avoid. This helper instead diffs the live
 * DOM against the next `[{id, html}]` list and **patches in place by key**:
 * unchanged rows are untouched, changed rows have only their innerHTML swapped
 * (same node, same slot — an attribution refinement sharpens without re-flashing),
 * new rows are inserted with a brief ambient highlight, and resolved rows
 * fade-collapse before removal (the inbox's auto-clear).
 *
 * Split like the smart-field: the pure plan (`planKeyedReconcile`) and the CSS /
 * client-runtime strings live here (vscode-free, so unit-testable); the consuming
 * panel embeds `keyedListStyles()` + `keyedListClientScript()` and calls
 * `OPKeyedList.render(container, items, opts)` from its webview script.
 */

export interface KeyedItem {
  id: string;
  html: string;
}

export interface KeyedReconcilePlan {
  /** Keys present before but absent now — fade/remove these. */
  removed: string[];
  /** Keys absent before but present now — insert + flash these. */
  added: string[];
  /** The next key order the DOM should match. */
  finalOrder: string[];
  /** Whether the surviving keys changed relative order (a reorder is needed). */
  reordered: boolean;
}

/**
 * The pure diff behind `OPKeyedList.render`: given the current DOM key order and
 * the next list's key order, decide what to remove, add, and whether survivors
 * need reordering. The client runtime mirrors this exactly; keeping it pure lets
 * the algorithm be asserted directly.
 */
export function planKeyedReconcile(prevKeys: string[], nextKeys: string[]): KeyedReconcilePlan {
  const prevSet = new Set(prevKeys);
  const nextSet = new Set(nextKeys);
  const removed = prevKeys.filter((key) => !nextSet.has(key));
  const added = nextKeys.filter((key) => !prevSet.has(key));
  // A reorder is needed iff the survivors, read in their prev order, do not
  // already appear in that same relative order in the next list.
  const survivorsPrev = prevKeys.filter((key) => nextSet.has(key));
  const survivorsNext = nextKeys.filter((key) => prevSet.has(key));
  let reordered = survivorsPrev.length !== survivorsNext.length;
  for (let i = 0; !reordered && i < survivorsPrev.length; i += 1) {
    reordered = survivorsPrev[i] !== survivorsNext[i];
  }
  return { removed, added, finalOrder: nextKeys.slice(), reordered };
}

/**
 * CSS for the remove-fade affordance. A panel includes this in its `<style>`
 * block. The insert-flash reuses the shared `.op-flash` animation from
 * `baseStyles()` (added on the new row's wrapper), so it is not redefined here —
 * one keyframe drives every surface's highlight. The `data-leaving` attribute
 * drives the fade so the reconciler can keep a resolving row in the flow for one
 * transition tick.
 */
export function keyedListStyles(): string {
  return `
    [data-key].op-leave { transition: opacity 0.3s ease-out, transform 0.3s ease-out; opacity: 0; transform: translateX(8px); pointer-events: none; }
  `;
}

/**
 * The `window.OPKeyedList` webview runtime. Vanilla DOM, no dependencies; emitted
 * as a string and run inline under the panel's nonce. `render(container, items,
 * opts)` reconciles `container`'s `[data-key]` children against `items`
 * (`[{id, html}]`), with options: `tag` (wrapper element, default `div`),
 * `itemClass` (class on new wrappers), `flash` (highlight inserts, default on),
 * `fade` (fade removals, default on), `leaveMs` (fade duration), and
 * `onMount(el, item)`. The reconcile
 * mirrors `planKeyedReconcile`: in-place patch keeps a row's node, slot, and any
 * inner focus/selection; survivors only move when their relative order changed.
 *
 * `onMount` is the TeX hook: it runs for exactly the rows this render inserted
 * or whose `html` it replaced, so a row the reconcile left alone is neither
 * re-rendered nor re-typeset. The row skeleton carries each mount's text as
 * escaped placeholder content, never empty, so the `html` comparison still
 * tracks a content change; `onMount` then fills the mounts from the item's raw
 * fields rather than reading them back out of the DOM.
 */
export function keyedListClientScript(): string {
  return `
window.OPKeyedList = (function () {
  function firstKept(node) {
    while (node && node.getAttribute && node.getAttribute('data-leaving') === '1') {
      node = node.nextElementSibling;
    }
    return node;
  }
  function render(container, items, opts) {
    if (!container) { return; }
    opts = opts || {};
    var tag = opts.tag || 'div';
    var fade = opts.fade !== false;
    var flash = opts.flash !== false;
    var leaveMs = opts.leaveMs || 320;

    // Index live, non-leaving children by key.
    var existing = {};
    var scan = container.firstElementChild;
    while (scan) {
      var k = scan.getAttribute('data-key');
      if (k !== null && scan.getAttribute('data-leaving') !== '1') { existing[k] = scan; }
      scan = scan.nextElementSibling;
    }

    // Build or patch each desired row (no reflash when the html is unchanged).
    var nextSet = {};
    var ordered = [];
    var mounted = [];
    var i, item, el;
    for (i = 0; i < items.length; i++) {
      item = items[i];
      nextSet[item.id] = true;
      el = existing[item.id];
      if (el) {
        if (el.__opHtml !== item.html) {
          el.innerHTML = item.html;
          el.__opHtml = item.html;
          mounted.push([el, item]);
        }
      } else {
        el = document.createElement(tag);
        el.setAttribute('data-key', item.id);
        if (opts.itemClass) { el.className = opts.itemClass; }
        el.innerHTML = item.html;
        el.__opHtml = item.html;
        if (flash) {
          // Reuse the shared .op-flash animation (baseStyles); clear the class on
          // animationend so a re-arrival can replay it and a double render still
          // flashes once (re-adding a present class does not restart the run).
          el.classList.add('op-flash');
          el.addEventListener('animationend', function () { el.classList.remove('op-flash'); }, { once: true });
        }
        mounted.push([el, item]);
      }
      ordered.push(el);
    }

    // Fade (or drop) rows whose key resolved away. They stay one tick for the
    // transition; the reorder below skips [data-leaving] nodes.
    var child = container.firstElementChild;
    while (child) {
      var nextChild = child.nextElementSibling;
      var ck = child.getAttribute('data-key');
      if (ck !== null && !nextSet[ck] && child.getAttribute('data-leaving') !== '1') {
        if (fade) {
          child.setAttribute('data-leaving', '1');
          child.classList.add('op-leave');
          (function (n) { setTimeout(function () { if (n.parentNode) { n.parentNode.removeChild(n); } }, leaveMs); })(child);
        } else {
          container.removeChild(child);
        }
      }
      child = nextChild;
    }

    // Minimal-move reorder: walk a cursor over the kept nodes; only insert a row
    // that is not already where it belongs (so untouched rows never reparent).
    var cursor = firstKept(container.firstElementChild);
    for (i = 0; i < ordered.length; i++) {
      el = ordered[i];
      if (el === cursor) {
        cursor = firstKept(cursor.nextElementSibling);
      } else {
        container.insertBefore(el, cursor);
      }
    }

    // Mount hook, last: the rows are in their final slots, so a mount that
    // measures or typesets sees the row where the user will. Exactly the
    // inserted and re-filled rows; the untouched ones are skipped.
    if (typeof opts.onMount === 'function') {
      for (i = 0; i < mounted.length; i++) {
        opts.onMount(mounted[i][0], mounted[i][1]);
      }
    }
  }
  return { render: render };
})();
`;
}
