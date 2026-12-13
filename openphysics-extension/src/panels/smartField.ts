import * as vscode from "vscode";
import { webviewDistUri, webviewVendorUri } from "./shared";

/**
 * Smart-field — the reusable editable-surface foundation.
 *
 * Every editable surface (settings, target/guidance editors, node content) mounts
 * smart-fields instead of hand-rolling a textarea + Save button. The component
 * bundles the three behaviours from the spec ("Cross-cutting UI mechanics"):
 *
 *   1. Debounced idle-autosave (~0.7s) + flush-on-blur — there is no Save button;
 *      "save" is the autosave flush. Semantic buttons (submit / propose / accept)
 *      survive elsewhere; plain persistence does not.
 *   2. Render-on-blur double-duty — TeX fields use the shared scientific reader
 *      (Markdown structure, KaTeX, and exact graph references); plain fields
 *      remain literal. Focus swaps the display for the untouched raw source.
 *      A panel with graph context passes exact labels through
 *      `OPSmartField.setReferences(labels)` before mounting fields.
 *      `OPSmartField.renderReaderInto(el, text)` renders complete read-only
 *      prose through that reader. `renderTexInto(el, text)` keeps the original
 *      fragment renderer for contexts such as proposal diff hunks, where a
 *      line's leading spaces and unmatched math delimiters are significant.
 *   3. Hover edit-affordance — a faint pencil/border cue on hover so rendered
 *      content still reads as editable.
 *
 * Optimistic concurrency (spec "Concurrency"): the editor captures the entity
 * revision at mount and each save carries that base revision. The host compares it
 * to the current server revision (`revisionsConflict`) and replies either
 * `smartfield:saved` (new revision) or `smartfield:conflict` (server value +
 * revision). On conflict the field surfaces a non-destructive reload / diff /
 * overwrite prompt — it never silently clobbers, and never auto-reloads a field
 * holding unsaved input: an external (SSE) update while editing shows a quiet
 * "updated elsewhere" nudge and defers the prompt to the next flush.
 *
 * Build note: the `window.OPSmartField` runtime is an esbuild entry
 * (`../webview/smartfield/main.ts` -> `dist/webview/smartfield.js`), so a hosting
 * panel loads it by URI rather than inlining it — `smartFieldScriptUri` builds
 * the URI, and the panel's `localResourceRoots` must include
 * `webviewDistRoot(context)`. The rest of the component is host-side: the CSS
 * (`smartFieldStyles`, vscode-free in `../smartFieldView` for test-inclusion) and
 * the protocol in `../smartFieldProtocol` (`isSmartFieldSaveRequest`,
 * `revisionsConflict`, the reply builders), both re-exported here so a panel
 * imports the whole component from `./smartField`.
 *
 * Panel wiring sketch:
 *
 *   // in renderHtml(): widen the CSP for KaTeX exactly as nodeInspectorPanel does,
 *   //   add <link href=assets.cssHref> to <head>, then near the body end:
 *   //   <script nonce src=assets.scriptSrc></script>          (optional; TeX only)
 *   //   <script nonce src=smartFieldScriptUri(context, webview)></script>
 *   //   <script nonce> const vscode = acquireVsCodeApi();
 *   //     OPSmartField.init(vscode);
 *   //     window.addEventListener('message', e => {
 *   //       if (OPSmartField.applyMessage(e.data)) return;   // smart-field owns it
 *   //       ...panel messages...
 *   //     });
 *   //     OPSmartField.mount(el, { fieldId, value, revision, kind:'tex'|'plain', multiline });
 *   //     vscode.postMessage({ type:'ready' }); </script>
 *
 *   // in handleMessage(): if (isSmartFieldSaveRequest(message)) { ...write...
 *   //   const reply = ok ? smartFieldSaved(id, rev) : smartFieldConflict(id, cur, curRev);
 *   //   this.post(reply.type, reply.payload); }
 */

export { smartFieldStyles } from "../smartFieldView";
export {
  SMARTFIELD_MESSAGE,
  isSmartFieldSaveRequest,
  revisionsConflict,
  smartFieldSaved,
  smartFieldConflict,
  smartFieldExternal,
  smartFieldError,
} from "../smartFieldProtocol";
export type {
  SmartFieldRevision,
  SmartFieldSaveRequest,
  SmartFieldReply,
} from "../smartFieldProtocol";

export interface SmartFieldKatexAssets {
  cssHref: string;
  scriptSrc: string;
}

/**
 * URIs for the reader fonts and KaTeX a TeX-rendering panel must load. The panel adds a
 * `<link rel="stylesheet" href="${cssHref}">` to its head, a
 * `<script nonce src="${scriptSrc}"></script>` before the smart-field script, and
 * widens its CSP with `style-src 'unsafe-inline' ${webview.cspSource}; font-src
 * ${webview.cspSource} data:`. These are the same URIs `nodeInspectorPanel`
 * reaches by calling `webviewVendorUri` itself, so the two wirings agree.
 * KaTeX is optional: a field of `kind: "tex"` degrades to raw text when
 * `window.katex` is absent, so a panel with no TeX fields can skip these
 * entirely.
 */
export function smartFieldKatexAssets(
  context: vscode.ExtensionContext,
  webview: vscode.Webview
): SmartFieldKatexAssets {
  return {
    cssHref: webviewVendorUri(context, webview, "reader/reader.css").toString(),
    scriptSrc: webviewVendorUri(context, webview, "katex/katex.min.js").toString(),
  };
}

/**
 * URI of the bundled `window.OPSmartField` runtime. The panel loads it as
 * `<script nonce="${token}" src="${smartFieldScriptUri(context, webview)}"></script>`
 * after KaTeX and before its own client script, and lists
 * `webviewDistRoot(context)` among its `localResourceRoots`.
 */
export function smartFieldScriptUri(
  context: vscode.ExtensionContext,
  webview: vscode.Webview
): vscode.Uri {
  return webviewDistUri(context, webview, "webview/smartfield.js");
}
