import * as path from "node:path";
import picomatch from "picomatch";
import * as vscode from "vscode";
import { tryOpenSystemPdfPage } from "./literatureSystemPdf";

/** Inspect contributions without activating extensions. Let VS Code itself
 * resolve editor priorities and user/workspace associations when opening. */
function hasPdfEditor(uri: vscode.Uri): boolean {
  const filename = uri.fsPath.replace(/\\/g, "/");
  const otherExtension = filename.replace(/\.pdf$/i, ".openphysics-non-pdf");
  return vscode.extensions.all.some((extension) => {
    const editors: unknown = extension.packageJSON?.contributes?.customEditors;
    if (!Array.isArray(editors)) return false;
    return editors.some((editor) => typeof editor?.viewType === "string" &&
      Array.isArray(editor.selector) && editor.selector.some((selector: { filenamePattern?: unknown }) => {
        if (typeof selector?.filenamePattern !== "string") return false;
        try {
          const pattern = selector.filenamePattern.replace(/\\/g, "/");
          const match = picomatch(pattern, { nocase: true, dot: true });
          // As in VS Code, patterns without a slash select a basename.
          const candidate = pattern.includes("/") ? filename : path.posix.basename(filename);
          const probe = pattern.includes("/") ? otherExtension : path.posix.basename(otherExtension);
          // A generic binary/hex editor does not establish PDF-viewing support.
          return match(candidate) && !match(probe);
        } catch {
          return false;
        }
      }));
  });
}

function tabsFor(uri: vscode.Uri): vscode.Tab[] {
  return vscode.window.tabGroups.all.flatMap((group) => group.tabs).filter((tab) => {
    const input = tab.input;
    return (input instanceof vscode.TabInputCustom || input instanceof vscode.TabInputText) &&
      input.uri.toString() === uri.toString();
  });
}

function activePdfTextTab(uri: vscode.Uri): vscode.Tab | undefined {
  const tab = vscode.window.tabGroups.activeTabGroup.activeTab;
  return tab?.input instanceof vscode.TabInputText && tab.input.uri.toString() === uri.toString() ? tab : undefined;
}

/** Open a catalog-validated local PDF. Page navigation is a separate optional
 * capability: never guess that a file-URI fragment reaches a viewer's UI. */
export async function openLiteraturePdf(
  pdf: string,
  page?: number,
  appendLine: (line: string) => void = () => undefined,
  openSystemPage: (pdf: string, page: number) => Promise<boolean> = tryOpenSystemPdfPage,
): Promise<void> {
  const uri = vscode.Uri.file(pdf);
  const preference = vscode.workspace.getConfiguration("openphysics.literature")
    .get<string>("pdfViewer", "vscode");
  if (!Number.isSafeInteger(page) || page! < 1) page = undefined;

  if (preference !== "system" && hasPdfEditor(uri)) {
    const before = new Set(tabsFor(uri));
    const existing = vscode.window.tabGroups.all.find((group) => group.tabs.some((tab) => before.has(tab)));
    try {
      appendLine(`Opening PDF with VS Code's editor association: ${pdf}.`);
      await vscode.commands.executeCommand("vscode.open", uri, {
        preview: false, viewColumn: existing?.viewColumn ?? vscode.ViewColumn.Beside,
      });
      // An option-only editor may need the user's first choice. Use VS Code's
      // own picker, including its Configure Default Editor action, without
      // creating another OpenPhysics-specific editor preference.
      if (activePdfTextTab(uri)) {
        await vscode.commands.executeCommand("workbench.action.reopenWithEditor");
        if (activePdfTextTab(uri)) {
          // Cancellation is not a request to launch an external application.
          const created = tabsFor(uri).filter((tab) => !before.has(tab) && tab.input instanceof vscode.TabInputText);
          if (created.length) await vscode.window.tabGroups.close(created);
          return;
        }
      }
      // Some providers (notably LaTeX Workshop) replace their custom-editor
      // hook with a webview tab, so absence of TabInputCustom is not failure.
      // Providers may also display their own error UI without rejecting the
      // open command. VS Code exposes no generic success signal for that UI.
      if (page !== undefined) appendLine(`Citation maps to PDF page ${page}; the VS Code viewer has no supported page-navigation adapter.`);
      return;
    } catch (error) {
      appendLine(`VS Code PDF opening failed; using the system viewer: ${error instanceof Error ? error.message : String(error)}`);
    }
  }

  if (page !== undefined && await openSystemPage(pdf, page)) {
    appendLine(`Opened PDF in the system viewer at page ${page}: ${pdf}.`);
    return;
  }
  appendLine(`Opening PDF in the system viewer: ${pdf}.${page === undefined ? "" : ` Citation maps to page ${page}; no supported page option is available.`}`);
  if (!await vscode.env.openExternal(uri)) throw new Error("No system application opened the PDF.");
}
