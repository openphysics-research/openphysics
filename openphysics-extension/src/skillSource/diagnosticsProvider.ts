import * as vscode from "vscode";
import * as fs from "fs";
import * as path from "path";
import type { AuthoringCatalog } from "./catalog";
import { SchemaSet, SkillDiagnostic, validateSkillSource } from "./diagnostics";
import { SkillBlockKind, schemaFileCandidates } from "./fieldMap";

/**
 * Where the schemas live when the daemon has not answered yet. The authored
 * tree ships as package data inside the Python package, so in a source
 * checkout it is workspace-relative at this path.
 */
export const FALLBACK_SCHEMA_DIRECTORY = "src/openphysics/skill-source/schemas";
const DEBOUNCE_MS = 200;

/**
 * Resolves the per-kind JSON Schemas off disk.
 *
 * The directory comes from the daemon's authoring catalog
 * (`source_roots.schemas`) so a moved or installed tree needs no client-side
 * knowledge of the layout; `FALLBACK_SCHEMA_DIRECTORY` covers the window
 * before the first catalog fetch lands. Because the resolved directory can
 * change when the catalog arrives, the cache is keyed by directory.
 */
export class FilesystemSchemaSet implements SchemaSet {
  private readonly cache = new Map<string, object | null>();

  constructor(
    private readonly workspaceRoot: string,
    private readonly schemaDirectory: () => string | undefined,
    private readonly reportMiss: (message: string) => void = () => {},
  ) {}

  forBlockKind(kind: SkillBlockKind, fragmentKind?: string): object | null {
    const directory = this.schemaDirectory() ?? FALLBACK_SCHEMA_DIRECTORY;
    const lookupKey = kind === "fragment"
      ? `${directory}\u0000fragment:${fragmentKind ?? ""}`
      : `${directory}\u0000block:${kind}`;
    if (this.cache.has(lookupKey)) {
      return this.cache.get(lookupKey) ?? null;
    }
    let parsed: object | null = null;
    const attempted: string[] = [];
    for (const file of schemaFileCandidates({ blockKind: kind, fragmentKind })) {
      const fullPath = path.isAbsolute(directory)
        ? path.join(directory, file)
        : path.join(this.workspaceRoot, directory, file);
      attempted.push(fullPath);
      try {
        parsed = JSON.parse(fs.readFileSync(fullPath, "utf8")) as object;
        break;
      } catch {
        // Missing or unparseable: fall through to the next candidate.
      }
    }
    if (parsed === null && attempted.length > 0) {
      // Without this the editor's schema diagnostics simply go dark, with no
      // signal that the schema directory moved or the daemon never answered.
      this.reportMiss(
        `skill-source schema lookup failed for ${
          kind === "fragment" ? `fragment kind '${fragmentKind ?? ""}'` : `block kind '${kind}'`
        }; tried: ${attempted.join(", ")}`,
      );
    }
    this.cache.set(lookupKey, parsed);
    return parsed;
  }
}

function severityForVscode(severity: SkillDiagnostic["severity"]): vscode.DiagnosticSeverity {
  return severity === "warning"
    ? vscode.DiagnosticSeverity.Warning
    : vscode.DiagnosticSeverity.Error;
}

export class SkillSourceDiagnosticsProvider {
  private readonly debounces = new Map<string, NodeJS.Timeout>();

  constructor(
    private readonly collection: vscode.DiagnosticCollection,
    private readonly catalog: AuthoringCatalog,
    private readonly schemas: SchemaSet,
  ) {}

  validate(document: vscode.TextDocument): void {
    const relPath = vscode.workspace.asRelativePath(document.uri, false);
    if (!relPath.includes("skill-source/")) {
      return;
    }
    const text = document.getText();
    const diagnostics = validateSkillSource(text, relPath, this.catalog, this.schemas).map(d => {
      const start = document.positionAt(d.range.start);
      const end = document.positionAt(d.range.end);
      const diag = new vscode.Diagnostic(new vscode.Range(start, end), d.message, severityForVscode(d.severity));
      diag.source = "openphysics-skills";
      diag.code = d.class;
      return diag;
    });
    this.collection.set(document.uri, diagnostics);
  }

  scheduleValidate(document: vscode.TextDocument): void {
    const key = document.uri.toString();
    const existing = this.debounces.get(key);
    if (existing) {
      clearTimeout(existing);
    }
    this.debounces.set(
      key,
      setTimeout(() => {
        this.debounces.delete(key);
        this.validate(document);
      }, DEBOUNCE_MS),
    );
  }

  dispose(): void {
    for (const handle of this.debounces.values()) {
      clearTimeout(handle);
    }
    this.debounces.clear();
  }
}

export function registerSkillSourceDiagnostics(
  collection: vscode.DiagnosticCollection,
  catalog: AuthoringCatalog,
  workspaceRoot: string,
  appendLine: (line: string) => void = () => {},
): vscode.Disposable {
  const reported = new Set<string>();
  const provider = new SkillSourceDiagnosticsProvider(
    collection,
    catalog,
    new FilesystemSchemaSet(
      workspaceRoot,
      () => catalog.schemasRoot(),
      message => {
        // One line per distinct miss: validate() runs on every keystroke.
        if (reported.has(message)) {
          return;
        }
        reported.add(message);
        appendLine(`[skill-source] ${message}`);
      },
    ),
  );
  // Validate any skill source documents that were already open at
  // activation time. Without this, diagnostics only fire after the user
  // edits or reopens the file.
  for (const doc of vscode.workspace.textDocuments) {
    provider.validate(doc);
  }
  const disposables: vscode.Disposable[] = [
    vscode.workspace.onDidOpenTextDocument(doc => provider.validate(doc)),
    vscode.workspace.onDidSaveTextDocument(doc => provider.validate(doc)),
    vscode.workspace.onDidChangeTextDocument(event => provider.scheduleValidate(event.document)),
    catalog.onDidChange(() => {
      for (const doc of vscode.workspace.textDocuments) {
        provider.validate(doc);
      }
    }),
  ];
  return new vscode.Disposable(() => {
    for (const d of disposables) {
      d.dispose();
    }
    provider.dispose();
  });
}
