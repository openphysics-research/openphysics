/**
 * Shared webview base stylesheet. Kept vscode-free (same convention as
 * `smartFieldView.ts`) so view modules and the dev harnesses can include it;
 * panels import it via `./panels/shared`.
 */
export function baseStyles(): string {
  return `
    body {
      margin: 0;
      padding: 0;
      font-family: var(--vscode-font-family);
      color: var(--vscode-foreground);
      background: var(--vscode-editor-background);
    }
    button, input, select, textarea {
      font: inherit;
      color: var(--vscode-input-foreground);
      background: var(--vscode-input-background);
      border: 1px solid var(--vscode-input-border, var(--vscode-panel-border));
      border-radius: 4px;
      padding: 4px 6px;
    }
    button {
      color: var(--vscode-button-foreground);
      background: var(--vscode-button-background);
      border-color: var(--vscode-button-background);
      cursor: pointer;
    }
    button.secondary {
      color: var(--vscode-button-secondaryForeground);
      background: var(--vscode-button-secondaryBackground);
      border-color: var(--vscode-button-secondaryBackground);
    }
    button:disabled {
      opacity: 0.5;
      cursor: default;
    }
    .toolbar {
      display: flex;
      gap: 8px;
      align-items: center;
      flex-wrap: wrap;
      padding: 8px;
      border-bottom: 1px solid var(--vscode-panel-border);
      box-sizing: border-box;
    }
    .muted {
      color: var(--vscode-descriptionForeground);
    }
    .error {
      color: var(--vscode-errorForeground);
    }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      border: 1px solid var(--vscode-panel-border);
      border-radius: 999px;
      padding: 2px 8px;
      margin: 2px;
      white-space: nowrap;
    }
    .panel {
      padding: 12px;
      box-sizing: border-box;
    }
    .section {
      border-top: 1px solid var(--vscode-panel-border);
      padding-top: 10px;
      margin-top: 10px;
    }
    h2, h3 {
      margin: 0 0 8px;
      font-weight: 600;
    }
    pre {
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      background: var(--vscode-textCodeBlock-background);
      padding: 8px;
      border-radius: 4px;
    }
    /* Shared "flash" highlight — one keyframe so every surface flashes the same:
       deep-link targets (dashboard cards), guidance/wizard entries, and
       keyed-list arrivals (inbox / activity-pulse new rows) all add op-flash.
       A symmetric fade in → brief hold → fade out; 0%/100% are left unset so it
       fades to/from each element's own background (transparent rows, sidebar
       cards). Trigger from JS: add the class, then clear it on animationend so a
       later re-visit replays; adding an already-present class does not restart
       the run, so a double-fired trigger still flashes once. */
    @keyframes op-flash {
      45%, 55% { background-color: var(--vscode-list-focusHighlightForeground, var(--vscode-editor-selectionBackground)); }
    }
    .op-flash { animation: op-flash 1s ease-in-out; }
  `;
}
