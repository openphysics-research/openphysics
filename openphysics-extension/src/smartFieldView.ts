/**
 * Smart-field webview CSS — the stylesheet a panel concatenates into its inline
 * `renderHtml`. The client runtime it styles is a bundle
 * (`webview/smartfield/main.ts` -> `dist/webview/smartfield.js`) the panel loads
 * as a `<script nonce src>`.
 *
 * This module is vscode-free on purpose: it sits at the top level (not under
 * `panels/`) so the test build includes it. The vscode-bound asset helpers and
 * the full usage docs live in `panels/smartField.ts`, which re-exports
 * everything here for one-import convenience.
 *
 * See `panels/smartField.ts` for the component overview and the optimistic
 * concurrency model.
 */

import { READER_STYLE } from "./webview/graph/reader";

/** CSS for the smart-field view/edit/hover/conflict states. Concatenate after
 *  `baseStyles()` inside the panel's `<style>` block. */
export function smartFieldStyles(): string {
  return `
    .op-sf { position: relative; display: block; }
    .op-sf-view {
      display: block;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      min-height: 1.4em;
      padding: 4px 6px;
      border: 1px solid var(--vscode-input-border, var(--vscode-panel-border));
      border-radius: 4px;
      cursor: text;
    }
    .op-sf:hover .op-sf-view {
      border-color: var(--vscode-input-border, var(--vscode-panel-border));
      background: var(--vscode-input-background);
    }
    .op-sf-view:focus { outline: 1px solid var(--vscode-focusBorder); }
    .op-sf-empty { color: var(--vscode-descriptionForeground); }
    .op-sf-cue {
      position: absolute;
      top: 3px;
      right: 5px;
      font-size: 11px;
      line-height: 1;
      opacity: 0;
      color: var(--vscode-descriptionForeground);
      pointer-events: none;
      transition: opacity 0.1s ease;
    }
    .op-sf:hover .op-sf-cue { opacity: 0.7; }
    .op-sf-input { display: none; width: 100%; box-sizing: border-box; }
    textarea.op-sf-input { min-height: 80px; resize: vertical; }
    .op-sf--editing .op-sf-view { display: none; }
    .op-sf--editing .op-sf-cue { display: none; }
    .op-sf--editing .op-sf-input { display: block; }
    .op-sf-status { min-height: 14px; margin-top: 2px; font-size: 11px; color: var(--vscode-descriptionForeground); }
    .op-sf--saved .op-sf-status { color: var(--vscode-testing-iconPassed, var(--vscode-charts-green, var(--vscode-descriptionForeground))); }
    .op-sf--stale .op-sf-status { color: var(--vscode-editorWarning-foreground, var(--vscode-descriptionForeground)); }
    .op-sf--error .op-sf-status { color: var(--vscode-errorForeground); }
    .op-sf-conflict {
      display: none;
      margin-top: 6px;
      padding: 8px;
      border: 1px solid var(--vscode-editorWarning-foreground, var(--vscode-panel-border));
      border-radius: 4px;
      background: var(--vscode-inputValidation-warningBackground, transparent);
    }
    .op-sf--conflict .op-sf-conflict { display: block; }
    .op-sf-conflict-actions { display: flex; gap: 6px; margin-top: 6px; flex-wrap: wrap; }
    .op-sf-diff { display: none; margin-top: 6px; }
    .op-sf-diff pre { margin: 4px 0; }
    .op-sf-diff-label { font-size: 11px; color: var(--vscode-descriptionForeground); }
    ${READER_STYLE}
  `;
}
