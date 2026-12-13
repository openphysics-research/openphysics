import { randomBytes } from "node:crypto";
import * as vscode from "vscode";

export { baseStyles } from "../panelStyles";

/**
 * The CSP nonce every panel's `script-src` is pinned to. It is what keeps an
 * injected `<script>` inert if any HTML builder ever misses an escape, so it
 * comes from the CSPRNG — `Math.random()` is a predictable PRNG whose state is
 * recoverable from its own output.
 */
export function nonce(): string {
  return randomBytes(24).toString("base64");
}

export function webviewVendorRoot(context: vscode.ExtensionContext): vscode.Uri {
  return vscode.Uri.joinPath(context.extensionUri, "dist", "webview-vendor");
}

export function webviewVendorUri(context: vscode.ExtensionContext, webview: vscode.Webview, assetPath: string): vscode.Uri {
  return webview.asWebviewUri(vscode.Uri.joinPath(webviewVendorRoot(context), ...assetPath.split("/")));
}

export function webviewDistRoot(context: vscode.ExtensionContext): vscode.Uri {
  return vscode.Uri.joinPath(context.extensionUri, "dist");
}

/** URI for a bundled webview entry under dist/ (e.g. `webview/graph.js`). */
export function webviewDistUri(context: vscode.ExtensionContext, webview: vscode.Webview, assetPath: string): vscode.Uri {
  return webview.asWebviewUri(vscode.Uri.joinPath(webviewDistRoot(context), ...assetPath.split("/")));
}

export function escapeHtml(value: unknown): string {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}
