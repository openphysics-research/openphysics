/**
 * Shared types + small helpers used by the split workflow panel files.
 * None of these are part of the panel surface; the named panel
 * classes live in their own files alongside their HTML templates.
 */

import * as vscode from "vscode";
import { BackendClient } from "../backendClient";
import {
  ExtensionSnapshot,
  ProjectGuidanceEntry,
  ProviderCapabilitiesResponse,
  SkillDiagnostics,
  SkillManifest,
  StaffConfig
} from "../types";
import { SkillDiffContentProvider } from "./skillDiffContentProvider";
import { BackendVersionState } from "../dashboardModel";

export type ClientProvider = () => Promise<BackendClient | undefined>;

export interface WorkflowPanelDeps {
  context: vscode.ExtensionContext;
  clientProvider: ClientProvider;
  snapshotProvider: () => ExtensionSnapshot;
  refresh: () => Promise<void>;
  appendLine: (line: string) => void;
  getBackendUpdateAvailable: () => boolean;
  /** The backend-setup detect state, for the dashboard's version-mismatch row. */
  getBackendVersionState: () => BackendVersionState | undefined;
  skillDiffProvider?: SkillDiffContentProvider;
}

export function cloneStaff(staff: StaffConfig): StaffConfig {
  return staff.map(m => ({ ...m, roles: [...m.roles] }));
}

export function sameJson(left: unknown, right: unknown): boolean {
  return JSON.stringify(left) === JSON.stringify(right);
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

export function stringOrUndefined(value: unknown): string | undefined {
  return typeof value === "string" && value ? value : undefined;
}


export function coerceGuidanceDraftEntries(entries: ProjectGuidanceEntry[]): ProjectGuidanceEntry[] {
  return entries.map((entry, index) => ({
    id: String(entry.id || `guidance-${index}`),
    title: typeof entry.title === "string" ? entry.title : "",
    content: String(entry.content ?? ""),
    enabled: Boolean(entry.enabled),
    ordering: typeof entry.ordering === "number" ? entry.ordering : index
  }));
}

export function currentArtifactDestinations(manifests: SkillManifest[]): string[] {
  const manifest = manifests[0];
  const targets = Array.isArray(manifest?.render_targets)
    ? manifest?.render_targets
    : Array.isArray(manifest?.manifest?.render_targets)
      ? manifest?.manifest?.render_targets
      : [];
  const destinations = new Set<string>();
  for (const target of targets) {
    if (target && typeof target === "object" && typeof target.destination === "string" && target.destination) {
      destinations.add(target.destination);
    }
  }
  return Array.from(destinations);
}

export function summarizeComposeResult(result: Record<string, unknown>): Record<string, unknown> {
  const renderTargets = Array.isArray(result.render_targets) ? result.render_targets : [];
  const diagnostics = Array.isArray(result.diagnostics) ? result.diagnostics : [];
  const notes = diagnostics
    .filter(item => isRecord(item) && typeof item.message === "string")
    .map(item => String(item.message));
  return {
    headline: result.ok === true ? "Composition completed." : "Composition finished with issues.",
    changed: isRecord(result.stored_manifest) ? String(result.stored_manifest.changed ?? "unknown") : "unknown",
    manifestId: isRecord(result.stored_manifest) ? stringOrUndefined(result.stored_manifest.manifest_id) : undefined,
    renderTargetCount: renderTargets.length,
    targets: renderTargets
      .map(item => isRecord(item) && typeof item.destination === "string" ? item.destination : "")
      .filter(Boolean),
    notes
  };
}

export function isProjectNotInitializedError(error: unknown): boolean {
  if (!error || typeof error !== "object") {
    return false;
  }
  const candidate = error as { status?: unknown };
  return candidate.status === 409;
}

export function validateScaffoldId(value: string): string | undefined {
  if (!value || !/^[a-z][a-z0-9_-]*$/.test(value)) {
    return "Use lowercase letters, digits, '_' or '-'; must start with a letter.";
  }
  return undefined;
}

export async function openScaffoldedFile(path: string): Promise<void> {
  try {
    const document = await vscode.workspace.openTextDocument(vscode.Uri.file(path));
    await vscode.window.showTextDocument(document, vscode.ViewColumn.One);
  } catch {
    vscode.window.showWarningMessage(
      `Created ${path}, but the editor could not open it automatically.`,
    );
  }
}

/* Re-exported small helpers that other modules (extension.ts, tests)
   import from this file's predecessor. Keep them here so the named
   import sites need no source change beyond their module specifier. */

export function providerName(provider: ProviderCapabilitiesResponse | undefined): string {
  return provider?.provider || "unknown";
}

export function diagnosticsStatus(diagnostics: SkillDiagnostics | undefined): string {
  if (!diagnostics) {
    return "unavailable";
  }
  return diagnostics.ok ? "ok" : "issues present";
}

export function manifestDestinations(manifests: SkillManifest[]): string[] {
  const destinations = new Set<string>();
  for (const manifest of manifests) {
    const nested = Array.isArray(manifest.manifest?.render_targets) ? manifest.manifest.render_targets : [];
    for (const target of nested) {
      if (target && typeof target === "object" && typeof target.destination === "string" && target.destination) {
        destinations.add(target.destination);
      }
    }
  }
  return Array.from(destinations);
}
