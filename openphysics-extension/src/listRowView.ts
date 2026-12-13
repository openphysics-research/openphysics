/**
 * Shared list-row idiom for item lists that carry a build-upon stance —
 * the Literature panel's catalog and staging rows and the wizard's page-2
 * import rows.
 * Kept vscode-free (same convention as `smartFieldView.ts`) so view modules
 * and the dev harnesses can include it; panels inline both strings into
 * their webview HTML.
 *
 * Row grammar: a fixed-width toggle column on the left, named once by the
 * caption row above the list, then the flexible content cell: a head line
 * (title, hover-revealed actions), a muted metadata line, and an optional
 * expandable detail block.
 *
 * The toggle is a two-segment [off|on] switch (`role="switch"`) whose
 * active segment is filled. The flip is optimistic: the visual flips on
 * gesture, and a host whose write fails re-posts its state, which
 * re-renders the list and restores the stored stance. Switch clicks never
 * bubble into the row's expand handler.
 */

/** The build-upon explanation both surfaces quote — the wizard's page-2 zone
 *  and the Literature panel's column caption stay in one voice by sharing it
 *  verbatim. */
export const BUILD_UPON_EXPLANATION =
  "Build upon: agents may cite this item directly as a foundation for graph " +
  "results. Left off, agents treat its content as unvetted — " +
  "claims from it enter the project only after being independently " +
  "re-derived and checked.";

/** The modal put to the user before an imported item is removed. Names the
 *  item and says exactly what goes: the copy the project holds, never the
 *  original, and the proposed target only while it is still untouched. */
export function removeImportConfirmation(
  kind: "document" | "transcript",
  label: string,
): string {
  const copy =
    kind === "document"
      ? "The copy under openphysics-imports/ is deleted; your original file is untouched."
      : "The imported transcript is deleted from openphysics-imports/; the shared conversation itself is untouched.";
  return (
    `Remove "${label}" from the project?\n\n${copy} ` +
    "The target proposed for it is removed only if it has not been edited or worked on."
  );
}

export function listRowStyles(): string {
  return `
    .op-list { font-size: 12px; margin: 2px 0 0; --op-toggle-col: 92px; }
    .op-list-caption {
      display: grid;
      grid-template-columns: var(--op-toggle-col) 1fr;
      gap: 0 8px;
      padding: 0 6px 3px;
      border-bottom: 1px solid var(--vscode-editorWidget-border, rgba(128,128,128,0.25));
      color: var(--vscode-descriptionForeground);
      font-size: 10px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.05em;
    }
    .op-list-caption .op-caption-label { display: inline-flex; gap: 4px; align-items: center; }
    .op-row {
      display: grid;
      grid-template-columns: var(--op-toggle-col) 1fr;
      gap: 0 8px;
      padding: 5px 6px;
      align-items: start;
    }
    .op-row + .op-row { border-top: 1px solid var(--vscode-editorWidget-border, rgba(128,128,128,0.2)); }
    .op-row:hover { background: var(--vscode-list-hoverBackground); }
    .op-row-toggle { padding-top: 1px; }
    .op-row-main { min-width: 0; }
    .op-row-head { display: flex; gap: 6px; align-items: center; min-width: 0; }
    .op-row-head.op-expandable { cursor: pointer; }
    .op-row-head:focus-visible { outline: 1px solid var(--vscode-focusBorder); outline-offset: 1px; }
    .op-row-chevron {
      flex: none; width: 11px;
      color: var(--vscode-descriptionForeground);
      font-size: 10px;
      transition: transform 0.12s ease;
      transform-origin: 45% 55%;
    }
    .op-row.expanded .op-row-chevron { transform: rotate(90deg); }
    .op-row-title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .op-row-title code { font-family: var(--vscode-editor-font-family, monospace); }
    .op-row-hover-actions { flex: none; display: flex; gap: 8px; visibility: hidden; }
    .op-row:hover .op-row-hover-actions,
    .op-row:focus-within .op-row-hover-actions { visibility: visible; }
    .op-row-meta {
      margin-top: 1px;
      color: var(--vscode-descriptionForeground);
      font-size: 11px;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }
    .op-row-detail {
      display: none;
      margin: 6px 0 2px;
      padding-top: 6px;
      border-top: 1px dotted var(--vscode-editorWidget-border, rgba(128,128,128,0.25));
    }
    .op-row.expanded .op-row-detail { display: block; }
    /* pre-wrap so a relevance note's own line breaks survive: the text is
       stored with them and collapsing them ran the paragraphs together. */
    .op-row-detail .op-detail-line { margin: 2px 0; overflow-wrap: anywhere; white-space: pre-wrap; }
    .op-row-empty { color: var(--vscode-descriptionForeground); font-size: 12px; padding: 4px 6px; }
    .op-link-action {
      background: none; border: none; padding: 0;
      color: var(--vscode-textLink-foreground);
      cursor: pointer; font: inherit; font-size: 11px;
    }
    .op-link-action:hover { text-decoration: underline; }
    .op-row-status { flex: none; width: 14px; text-align: center; }
    .op-row-status.ok { color: var(--vscode-testing-iconPassed, #73c991); }
    .op-row-status.bad { color: var(--vscode-errorForeground, #f48771); }
    .op-row-status.pending { color: var(--vscode-descriptionForeground); }
    .op-row-error {
      margin-top: 1px;
      color: var(--vscode-errorForeground, #f48771);
      font-size: 11px;
      white-space: normal;
      overflow-wrap: anywhere;
    }
    .op-row-remove {
      flex: none; cursor: pointer;
      background: none; border: none; padding: 0 2px;
      color: var(--vscode-descriptionForeground); font: inherit;
    }
    .op-row-remove:hover { color: var(--vscode-errorForeground, #f48771); }
    .op-row-remove[disabled] { opacity: 0.4; cursor: default; }
    .op-row-remove[disabled]:hover { color: var(--vscode-descriptionForeground); }
    .op-row-progress {
      height: 3px; margin: 3px 0 0;
      background: var(--vscode-editorWidget-border, rgba(128,128,128,0.25));
      border-radius: 2px; overflow: hidden;
    }
    .op-row-progress-fill {
      height: 100%; width: 35%;
      background: var(--vscode-progressBar-background, #0e70c0);
      animation: op-progress-indeterminate 1.2s ease-in-out infinite;
    }
    @keyframes op-progress-indeterminate { from { margin-left: -35%; } to { margin-left: 100%; } }
    /* A row that is its own progress bar: the background fills left to right
       as the copy lands (\`--op-fill\`, a percentage set through
       OPListRow.setFill), then the row flashes once and rests. */
    .op-row-fill {
      background-image: linear-gradient(
        to right,
        color-mix(in srgb, var(--vscode-progressBar-background, #0e70c0) 28%, transparent) var(--op-fill, 0%),
        transparent var(--op-fill, 0%)
      );
    }
    .op-info {
      display: inline-flex; align-items: center; justify-content: center;
      width: 13px; height: 13px; border-radius: 50%;
      border: 1px solid currentColor;
      font-size: 9px; font-style: italic; line-height: 1;
      cursor: help; opacity: 0.5; flex: none;
      text-transform: none; letter-spacing: normal; font-weight: normal;
    }
    .op-info:hover { opacity: 0.85; }
    .op-switch {
      display: inline-flex;
      align-items: center;
      border: 1px solid var(--vscode-input-border, var(--vscode-panel-border));
      border-radius: 999px;
      /* Keep the track transparent: in common VS Code themes the input and
         secondary-button backgrounds are identical, which made the selected
         off segment blend into the track and appear to vanish. */
      background: transparent;
      padding: 1px;
      cursor: pointer;
      user-select: none;
      font-size: 10px;
      line-height: 1;
      letter-spacing: 0.04em;
      text-transform: uppercase;
    }
    .op-switch .op-switch-seg {
      position: relative;
      padding: 3px 8px;
      border-radius: 999px;
      color: var(--vscode-descriptionForeground);
    }
    .op-switch[aria-checked="false"] .op-switch-off {
      background: var(--vscode-button-secondaryBackground, var(--vscode-badge-background));
      color: var(--vscode-button-secondaryForeground, var(--vscode-badge-foreground));
    }
    .op-switch[aria-checked="true"] .op-switch-on {
      background: var(--vscode-button-background);
      color: var(--vscode-button-foreground);
    }
    .op-switch[aria-checked="false"] .op-switch-off,
    .op-switch[aria-checked="true"] .op-switch-on {
      font-weight: 600;
      /* Inset keeps the cue inside the existing segment box, so changing
         stance cannot change the switch's dimensions. */
      box-shadow: inset 0 0 0 1px var(--vscode-contrastActiveBorder, currentColor);
    }
    .op-switch[aria-checked="false"] .op-switch-off::after,
    .op-switch[aria-checked="true"] .op-switch-on::after {
      content: "";
      position: absolute;
      inset: 0;
      border: 1px solid var(--vscode-contrastActiveBorder, currentColor);
      border-radius: inherit;
      pointer-events: none;
    }
    @media (forced-colors: active) {
      /* Forced-colors may suppress shadows; retain a currentColor outline
         cue which remains visible against the selected segment. */
      .op-switch[aria-checked="false"] .op-switch-off,
      .op-switch[aria-checked="true"] .op-switch-on {
        box-shadow: none;
      }
      .op-switch[aria-checked="false"] .op-switch-off::after,
      .op-switch[aria-checked="true"] .op-switch-on::after {
        border-color: currentColor;
        outline: 1px solid currentColor;
        outline-offset: -1px;
      }
    }
    .op-switch:hover { border-color: var(--vscode-focusBorder); }
    .op-switch:focus-visible { outline: 1px solid var(--vscode-focusBorder); outline-offset: 1px; }
  `;
}

/**
 * Installs `window.OPListRow`:
 *   - `buildSwitch(opts)` — the [off|on] segmented switch element.
 *     opts: `{checked, onChange(next), ariaLabel?, title?, onLabel?,
 *     offLabel?}`. The visual flips before `onChange` runs; a host that
 *     rejects the write re-posts state and the re-render restores it.
 *   - `buildCaption(opts?)` — the column caption row (`{infoTitle?}`; when
 *     set, an (i) marker carrying that explanation joins the label).
 *   - `wireExpand(row, head, onToggle?)` — make a head line toggle its row's
 *     `.expanded` class by click or Space/Enter; `onToggle(expanded)` fires
 *     after each flip so callers can persist open rows across re-renders.
 *     Keys pressed on interactive children of the head (e.g. a hover
 *     action button) are left to the child.
 *   - `setFill(row, done, total)` — paint the row's background as a progress
 *     bar `done / total` of the way across; `clearFill(row)` rests it.
 *   - `flash(row)` — the shared one-shot highlight (`.op-flash`), cleared on
 *     animationend so a later trigger replays.
 */
export function listRowClientScript(): string {
  return `
(function () {
  if (window.OPListRow) { return; }

  function buildSwitch(opts) {
    var el = document.createElement('div');
    el.className = 'op-switch';
    el.setAttribute('role', 'switch');
    el.setAttribute('tabindex', '0');
    el.setAttribute('aria-checked', opts.checked ? 'true' : 'false');
    if (opts.ariaLabel) { el.setAttribute('aria-label', opts.ariaLabel); }
    if (opts.title) { el.title = opts.title; }
    var off = document.createElement('span');
    off.className = 'op-switch-seg op-switch-off';
    off.textContent = opts.offLabel || 'off';
    var on = document.createElement('span');
    on.className = 'op-switch-seg op-switch-on';
    on.textContent = opts.onLabel || 'on';
    el.appendChild(off);
    el.appendChild(on);
    function flip(ev) {
      ev.preventDefault();
      ev.stopPropagation();
      var next = el.getAttribute('aria-checked') !== 'true';
      el.setAttribute('aria-checked', next ? 'true' : 'false');
      if (opts.onChange) { opts.onChange(next); }
    }
    el.addEventListener('click', flip);
    el.addEventListener('keydown', function (ev) {
      if (ev.key === ' ' || ev.key === 'Enter') { flip(ev); }
    });
    return el;
  }

  function buildCaption(opts) {
    var caption = document.createElement('div');
    caption.className = 'op-list-caption';
    var label = document.createElement('span');
    label.className = 'op-caption-label';
    var text = document.createElement('span');
    text.textContent = 'Build upon';
    label.appendChild(text);
    if (opts && opts.infoTitle) {
      var info = document.createElement('span');
      info.className = 'op-info';
      info.textContent = 'i';
      info.title = opts.infoTitle;
      info.setAttribute('aria-label', 'Build-upon toggle explanation');
      label.appendChild(info);
    }
    caption.appendChild(label);
    caption.appendChild(document.createElement('span'));
    return caption;
  }

  function wireExpand(row, head, onToggle) {
    head.classList.add('op-expandable');
    head.setAttribute('tabindex', '0');
    head.setAttribute('role', 'button');
    head.setAttribute('aria-expanded', row.classList.contains('expanded') ? 'true' : 'false');
    function toggle(ev) {
      ev.preventDefault();
      row.classList.toggle('expanded');
      var isOpen = row.classList.contains('expanded');
      head.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
      if (onToggle) { onToggle(isOpen); }
    }
    head.addEventListener('click', toggle);
    head.addEventListener('keydown', function (ev) {
      // Keys aimed at an interactive child (a hover action button) must
      // activate the child, not the row.
      if (ev.target !== head) { return; }
      if (ev.key === ' ' || ev.key === 'Enter') { toggle(ev); }
    });
  }

  function setFill(row, done, total) {
    var fraction = total > 0 ? Math.min(1, Math.max(0, done / total)) : 0;
    row.classList.add('op-row-fill');
    row.style.setProperty('--op-fill', Math.round(fraction * 100) + '%');
  }

  function clearFill(row) {
    row.classList.remove('op-row-fill');
    row.style.removeProperty('--op-fill');
  }

  function flash(row) {
    row.classList.add('op-flash');
    row.addEventListener('animationend', function () { row.classList.remove('op-flash'); }, { once: true });
  }

  window.OPListRow = {
    buildSwitch: buildSwitch,
    buildCaption: buildCaption,
    wireExpand: wireExpand,
    setFill: setFill,
    clearFill: clearFill,
    flash: flash,
  };
})();
  `;
}
