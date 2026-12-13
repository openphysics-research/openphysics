import * as vscode from "vscode";
import { SKILL_SOURCE_SELECTOR } from "./completion";
import { computeSubstitutionSemanticTokens } from "./semanticTokensLogic";

const legend = new vscode.SemanticTokensLegend(["operator", "variable"]);

class SkillSourceSemanticTokensProvider implements vscode.DocumentSemanticTokensProvider {
  provideDocumentSemanticTokens(document: vscode.TextDocument): vscode.SemanticTokens {
    const builder = new vscode.SemanticTokensBuilder(legend);
    const text = document.getText();
    const relPath = vscode.workspace.asRelativePath(document.uri, false);
    for (const token of computeSubstitutionSemanticTokens(text, relPath)) {
      const start = document.positionAt(token.range.start);
      const end = document.positionAt(token.range.end);
      builder.push(new vscode.Range(start, end), token.tokenType);
    }
    return builder.build();
  }
}

export function registerSkillSourceSemanticTokens(): vscode.Disposable {
  return vscode.languages.registerDocumentSemanticTokensProvider(
    SKILL_SOURCE_SELECTOR,
    new SkillSourceSemanticTokensProvider(),
    legend,
  );
}
