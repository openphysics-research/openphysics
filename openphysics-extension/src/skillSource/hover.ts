import * as vscode from "vscode";
import type { BackendClient } from "../backendClient";
import type { AuthoringCatalog } from "./catalog";
import { SKILL_SOURCE_SELECTOR } from "./completion";
import { CatalogEntry } from "./fieldMap";
import { HoverBodyProvider, computeHoverPayload } from "./hoverLogic";

class CachedBodyProvider implements HoverBodyProvider {
  private readonly cache = new Map<string, string>();
  private readonly inflight = new Map<string, Promise<void>>();
  private generation = 0;

  constructor(private readonly client: BackendClient) {}

  bodyFor(entry: CatalogEntry): string | null {
    return this.cache.get(entry.id) ?? null;
  }

  clear(): void {
    this.generation += 1;
    this.cache.clear();
    this.inflight.clear();
  }

  async ensureFetched(entry: CatalogEntry): Promise<void> {
    if (this.cache.has(entry.id)) {
      return;
    }
    const generation = this.generation;
    let pending = this.inflight.get(entry.id);
    if (!pending) {
      pending = (async () => {
        try {
          const detail = await this.client.skillSourceBlock(entry.id);
          const body = (detail as { body?: string }).body;
          if (typeof body === "string" && generation === this.generation) {
            this.cache.set(entry.id, body);
          }
        } catch {
          // ignore — hover falls back to summary
        }
      })();
      this.inflight.set(entry.id, pending);
    }
    await pending;
    this.inflight.delete(entry.id);
  }
}

export class SkillSourceHoverProvider implements vscode.HoverProvider, vscode.Disposable {
  private readonly bodyProvider: CachedBodyProvider;
  private readonly catalogSubscription: { dispose: () => void };

  constructor(
    private readonly catalog: AuthoringCatalog,
    client: BackendClient,
  ) {
    this.bodyProvider = new CachedBodyProvider(client);
    this.catalogSubscription = this.catalog.onDidChange(() => this.bodyProvider.clear());
  }

  async provideHover(
    document: vscode.TextDocument,
    position: vscode.Position,
  ): Promise<vscode.Hover | null> {
    const relPath = vscode.workspace.asRelativePath(document.uri, false);
    const text = document.getText();
    const offset = document.offsetAt(position);
    // First pass to find the entry and trigger body fetch.
    const initial = computeHoverPayload(text, offset, relPath, this.catalog, this.bodyProvider);
    if (!initial) {
      return null;
    }
    if (initial.entry) {
      await this.bodyProvider.ensureFetched(initial.entry);
    }
    const final = computeHoverPayload(text, offset, relPath, this.catalog, this.bodyProvider);
    if (!final) {
      return null;
    }
    const start = document.positionAt(final.range.start);
    const end = document.positionAt(final.range.end);
    return new vscode.Hover(new vscode.MarkdownString(final.markdown), new vscode.Range(start, end));
  }

  dispose(): void {
    this.catalogSubscription.dispose();
    this.bodyProvider.clear();
  }
}

export function registerSkillSourceHover(
  catalog: AuthoringCatalog,
  client: BackendClient,
): vscode.Disposable {
  const provider = new SkillSourceHoverProvider(catalog, client);
  const registration = vscode.languages.registerHoverProvider(
    SKILL_SOURCE_SELECTOR,
    provider,
  );
  return vscode.Disposable.from(registration, provider);
}
