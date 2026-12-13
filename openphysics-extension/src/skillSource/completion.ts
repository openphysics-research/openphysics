import * as vscode from "vscode";
import type { AuthoringCatalog } from "./catalog";
import { computeCompletionPayload } from "./completionLogic";

export const SKILL_SOURCE_SELECTOR: vscode.DocumentSelector = {
  language: "markdown",
  pattern: "**/skill-source/**/*.md",
};

export const SKILL_SOURCE_COMPLETION_TRIGGER_CHARACTERS = [
  ".",
  "_",
  "-",
  "{",
  "[",
  " ",
  ..."abcdefghijklmnopqrstuvwxyz",
];

export class SkillSourceCompletionProvider implements vscode.CompletionItemProvider {
  constructor(private readonly catalog: AuthoringCatalog) {}

  provideCompletionItems(
    document: vscode.TextDocument,
    position: vscode.Position,
  ): vscode.CompletionItem[] {
    const relPath = vscode.workspace.asRelativePath(document.uri, false);
    const text = document.getText();
    const offset = document.offsetAt(position);
    const payload = computeCompletionPayload(text, offset, relPath, this.catalog);
    if (!payload) {
      return [];
    }
    const start = document.positionAt(payload.range.start);
    const end = document.positionAt(payload.range.end);
    const range = new vscode.Range(start, end);
    return payload.entries.map(entry => {
      const item = new vscode.CompletionItem(
        entry.id,
        entry.kind === "substitution"
          ? vscode.CompletionItemKind.Variable
          : vscode.CompletionItemKind.Reference,
      );
      item.detail = entry.displayName;
      if (entry.summary) {
        item.documentation = new vscode.MarkdownString(entry.summary);
      }
      if (entry.insertText) {
        item.insertText = entry.insertText;
      }
      if (entry.filterText) {
        item.filterText = entry.filterText;
      }
      item.range = range;
      return item;
    });
  }
}

export function registerSkillSourceCompletion(
  catalog: AuthoringCatalog,
): vscode.Disposable {
  return vscode.languages.registerCompletionItemProvider(
    SKILL_SOURCE_SELECTOR,
    new SkillSourceCompletionProvider(catalog),
    ...SKILL_SOURCE_COMPLETION_TRIGGER_CHARACTERS,
  );
}
