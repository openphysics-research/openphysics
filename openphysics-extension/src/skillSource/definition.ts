import * as vscode from "vscode";
import * as path from "path";
import type { AuthoringCatalog } from "./catalog";
import { SKILL_SOURCE_SELECTOR } from "./completion";
import { computeDefinition } from "./definitionLogic";

export class SkillSourceDefinitionProvider implements vscode.DefinitionProvider {
  constructor(
    private readonly catalog: AuthoringCatalog,
    private readonly workspaceRoot: string,
  ) {}

  provideDefinition(
    document: vscode.TextDocument,
    position: vscode.Position,
  ): vscode.Definition | null {
    const relPath = vscode.workspace.asRelativePath(document.uri, false);
    const text = document.getText();
    const offset = document.offsetAt(position);
    const result = computeDefinition(text, offset, relPath, this.catalog);
    if (!result) {
      return null;
    }
    const target = path.isAbsolute(result.sourcePath)
      ? result.sourcePath
      : path.join(this.workspaceRoot, result.sourcePath);
    return new vscode.Location(vscode.Uri.file(target), new vscode.Position(0, 0));
  }
}

export function registerSkillSourceDefinition(
  catalog: AuthoringCatalog,
  workspaceRoot: string,
): vscode.Disposable {
  return vscode.languages.registerDefinitionProvider(
    SKILL_SOURCE_SELECTOR,
    new SkillSourceDefinitionProvider(catalog, workspaceRoot),
  );
}
