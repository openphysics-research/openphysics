import * as vscode from "vscode";

export const SKILL_DIFF_SCHEME = "openphysics-skill-diff";

export class SkillDiffContentProvider implements vscode.TextDocumentContentProvider {
  private readonly emitter = new vscode.EventEmitter<vscode.Uri>();
  readonly onDidChange = this.emitter.event;
  private readonly cache = new Map<string, string>();

  set(side: "persisted" | "current", targetId: string, content: string): vscode.Uri {
    const safeId = encodeURIComponent(targetId);
    const uri = vscode.Uri.parse(`${SKILL_DIFF_SCHEME}:${side}/${safeId}.md`);
    this.cache.set(uri.toString(), content);
    this.emitter.fire(uri);
    return uri;
  }

  provideTextDocumentContent(uri: vscode.Uri): string {
    return this.cache.get(uri.toString()) ?? "";
  }
}
