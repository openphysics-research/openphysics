import * as vscode from "vscode";
import { randomUUID } from "node:crypto";

import { BackendClient } from "../backendClient";
import { resolveLiteratureReference } from "../literatureReferences";
import { literaturePdfPage } from "../literaturePdfLocation";
import {
  arrangePapers,
  asCatalogSort,
  CATALOG_SORT_OPTIONS,
  CatalogSort,
  DEFAULT_CATALOG_SORT,
  PDF_NOT_DOWNLOADED,
} from "../literatureCatalogView";
import {
  BUILD_UPON_EXPLANATION,
  listRowClientScript,
  listRowStyles,
  removeImportConfirmation,
} from "../listRowView";
import {
  BuildPolicy,
  LiteratureStatePayload,
  OnboardItem,
  ShareLinkRow,
} from "../types";
import { OpenPhysicsWebviewPanel, WebviewPanelOptions } from "./webviewPanelBase";
import { baseStyles, nonce, webviewDistRoot, webviewVendorRoot } from "./shared";
import { smartFieldKatexAssets, smartFieldScriptUri } from "./smartField";

/**
 * The external URL one paper identifier addresses. **One definition each**: the
 * host reconstructs the permitted URL with these functions and the webview's
 * request is built by the same source (:data:`PAPER_LINK_SCRIPT` injects their
 * bodies), so the host's exact-match check compares like with like rather than
 * trusting a string the webview composed.
 *
 * INSPIRE stores no record id, so the literature record is addressed through the
 * search form on the texkey.
 */
export function arxivAbsUrl(arxivId: string): string {
  return "https://arxiv.org/abs/" + encodeURI(arxivId);
}

export function doiUrl(doi: string): string {
  return "https://doi.org/" + encodeURI(doi);
}

export function inspireLiteratureUrl(texkey: string): string {
  return "https://inspirehep.net/literature?q=texkey%3A" + encodeURIComponent(texkey);
}

/** The builders above, as webview-injectable source. */
const PAPER_LINK_SCRIPT = [
  `const arxivAbsUrl = ${arxivAbsUrl.toString()};`,
  `const doiUrl = ${doiUrl.toString()};`,
  `const inspireLiteratureUrl = ${inspireLiteratureUrl.toString()};`,
].join("\n    ");

export interface LiteraturePanelDeps {
  context: vscode.ExtensionContext;
  client: BackendClient;
  workspaceRoot: string | undefined;
  appendLine: (line: string) => void;
  /** Cadence of the import progress poll. Overridden by tests that have no
   *  reason to wait out real seconds. */
  pollIntervalMs?: number;
  /** Optional source-to-PDF lookup, injectable for hosts without TeX tools. */
  pdfPageLookup?: typeof literaturePdfPage;
  /** Host-owned PDF opener applies the user's configured viewer preference. */
  openPdf?: (path: string, page?: number) => Promise<void>;
}

/** How often the panel reads `GET /literature/import/progress` while a commit
 *  is in flight. */
const IMPORT_POLL_INTERVAL_MS = 1000;

/** A staged document row: picked, not yet imported; ``error`` carries the
 *  backend's per-item reason when a commit skipped it. */
type StagedFileRow = OnboardItem & { error?: string };

/**
 * Literature panel: the catalog browser plus mid-project intake.
 *
 * Lists the registered catalog (`GET /literature/state`) with the per-paper
 * build-upon switch, and hosts the intake — register papers by identifier,
 * stage documents, stage chat share links — behind toolbar actions. Rows
 * carry their build-upon switch while staged, and an explicit Import commits
 * them through the same `POST /literature/import` the wizard's page-2 list
 * uses; the imported-material list below the catalog carries the same rows
 * the wizard shows, each with the one remove control that deletes an import.
 */
export class LiteraturePanel extends OpenPhysicsWebviewPanel {
  /** Editor view type. The revival registry in `extension.ts` keys on it,
   *  so it is the class's own published name rather than a literal. */
  static readonly viewType = "openphysicsLiterature";

  private client: BackendClient;
  private statePayload: LiteratureStatePayload | undefined;
  private stagedFiles: StagedFileRow[] = [];
  private stagedLinks: ShareLinkRow[] = [];
  private busy: "register" | "import_files" | "import_links" | null = null;
  private lastError = "";
  /** Toolbar browse state. Host-held like the staged rows, so a refresh or an
   *  SSE-driven repost re-renders the list the user is currently looking at. */
  private query = "";
  private sort: CatalogSort = DEFAULT_CATALOG_SORT;
  private focusedPaperKey?: string;

  protected readonly options: WebviewPanelOptions;

  constructor(private readonly deps: LiteraturePanelDeps) {
    super();
    this.client = deps.client;
    this.options = {
      viewType: LiteraturePanel.viewType,
      title: "Literature",
      viewColumn: vscode.ViewColumn.Active,
      localResourceRoots: [webviewVendorRoot(deps.context), webviewDistRoot(deps.context)],
    };
  }

  setClient(client: BackendClient): void {
    this.client = client;
  }

  async open(): Promise<void> {
    this.ensurePanel();
    await this.refresh();
  }

  /** Resolve prose citations through the current catalog. A source location
   *  may provide a page hint through a confined, existing SyncTeX sidecar. */
  async openReference(reference: string): Promise<void> {
    try {
      this.statePayload = await this.client.getLiteratureState();
      this.lastError = "";
    } catch (error) {
      this.deps.appendLine(`Literature reference unavailable: ${error instanceof Error ? error.message : String(error)}`);
      return;
    }
    const resolved = resolveLiteratureReference(
      reference,
      new Set(this.statePayload.papers.map((paper) => paper.paper_key)),
    );
    if (!resolved) return;
    const paper = this.statePayload.papers.find((row) => row.paper_key === resolved.paperKey)!;
    if (paper.local_pdf) {
      const page = await (this.deps.pdfPageLookup ?? literaturePdfPage)(paper.local_pdf, resolved);
      if (page !== undefined) {
        this.deps.appendLine(`SyncTeX mapped ${reference} to PDF page ${page}.`);
      }
      await this.openLocalPdf(paper.local_pdf, page);
      return;
    }
    this.query = paper.paper_key;
    this.focusedPaperKey = paper.paper_key;
    this.ensurePanel();
    this.postState();
  }

  async refresh(notice = "", landed: string[] = []): Promise<void> {
    if (!this.hasPanel) {
      return;
    }
    try {
      this.statePayload = await this.client.getLiteratureState();
      this.lastError = "";
    } catch (error) {
      this.lastError = error instanceof Error ? error.message : String(error);
      this.deps.appendLine(`Literature panel refresh failed: ${this.lastError}`);
    }
    this.postState(notice, landed);
  }

  private postState(notice = "", landed: string[] = []): void {
    // The catalog goes over filtered and ordered: the browse rules live in one
    // pure module rather than being restated in the webview's script. `count`
    // stays the catalog's own size so the toolbar can say how much of it the
    // current search is showing.
    const payload = this.statePayload
      ? {
          ...this.statePayload,
          papers: this.focusedPaperKey
            ? this.statePayload.papers.filter((paper) => paper.paper_key === this.focusedPaperKey)
            : arrangePapers(this.statePayload.papers, this.query, this.sort),
        }
      : null;
    this.post("state", {
      payload,
      stagedFiles: this.stagedFiles,
      stagedLinks: this.stagedLinks,
      busy: this.busy,
      error: this.lastError,
      notice,
      query: this.query,
      sort: this.sort,
      focusedPaperKey: this.focusedPaperKey,
      landed,
    });
  }

  protected async handleMessage(message: any): Promise<void> {
    switch (message?.type) {
      case "refresh":
        await this.refresh();
        return;
      case "set_build_policy":
        await this.setBuildPolicy(message);
        return;
      case "set_imported_policy":
        await this.setImportedPolicy(message);
        return;
      case "pick_files":
        await this.pickFiles(message.kind === "folder" ? "folder" : "files");
        return;
      case "set_staged_file_policy": {
        const row = this.stagedFiles.find((item) => item.path === message.path);
        if (row) {
          row.build_policy =
            message.build_policy === "buildable" ? "buildable" : "do_not_build";
        }
        this.postState();
        return;
      }
      case "remove_staged_file":
        this.stagedFiles = this.stagedFiles.filter(
          (item) => item.path !== message.path
        );
        this.postState();
        return;
      case "add_share_link":
        await this.addShareLink(String(message.url ?? ""));
        return;
      case "set_staged_link_policy": {
        const row = this.stagedLinks.find((item) => item.url === message.url);
        if (row) {
          row.build_policy =
            message.build_policy === "buildable" ? "buildable" : "do_not_build";
        }
        this.postState();
        return;
      }
      case "remove_staged_link":
        this.stagedLinks = this.stagedLinks.filter(
          (item) => item.url !== message.url
        );
        this.postState();
        return;
      case "commit_files":
        await this.commitFiles();
        return;
      case "commit_links":
        await this.commitLinks();
        return;
      case "remove_imported":
        await this.removeImported(message);
        return;
      case "register_papers":
        await this.registerPapers(message);
        return;
      case "browse":
        this.query = String(message.query ?? "");
        this.sort = asCatalogSort(message.sort);
        this.focusedPaperKey = undefined;
        this.postState();
        return;
      case "open_pdf":
        await this.openLocalPdf(String(message.path ?? ""));
        return;
      case "open_url":
        await this.openExternalUrl(String(message.url ?? ""));
        return;
      default:
        return;
    }
  }

  protected handleError(error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    this.deps.appendLine(`Literature panel error: ${message}`);
    this.lastError = message;
    this.postState();
  }

  private async setBuildPolicy(message: any): Promise<void> {
    const identifier = String(message.identifier ?? "").trim();
    const policy: BuildPolicy =
      message.build_policy === "buildable" ? "buildable" : "do_not_build";
    if (!identifier) {
      return;
    }
    try {
      await this.client.setPaperBuildPolicy(identifier, policy);
      const row = this.statePayload?.papers.find(
        (paper) => paper.paper_key === identifier
      );
      if (row) {
        row.build_policy = policy;
      }
      this.lastError = "";
    } catch (error) {
      // The switch already flipped in the webview (optimistic); the state
      // repost re-renders the row from the host's cached payload, whose
      // stance was never updated, so the switch reverts.
      this.lastError = error instanceof Error ? error.message : String(error);
      this.deps.appendLine(
        `Build-policy update failed for ${identifier}: ${this.lastError}`
      );
    }
    this.postState();
  }

  private async setImportedPolicy(message: any): Promise<void> {
    const kind = message.kind === "transcript" ? "transcript" : "document";
    const key = String(message.key ?? "").trim();
    const policy: BuildPolicy =
      message.build_policy === "buildable" ? "buildable" : "do_not_build";
    if (!key) {
      return;
    }
    try {
      await this.client.setImportedMaterialPolicy(kind, key, policy);
      if (kind === "document") {
        const row = this.statePayload?.files.find((item) => item.path === key);
        if (row) {
          row.build_policy = policy;
        }
      } else {
        const row = this.statePayload?.transcripts.find(
          (item) => item.share_url === key
        );
        if (row) {
          row.build_policy = policy;
        }
      }
      this.lastError = "";
    } catch (error) {
      // Optimistic flip in the webview; the repost re-renders from the
      // cached payload, whose stance was never updated, so the switch
      // reverts.
      this.lastError = error instanceof Error ? error.message : String(error);
      this.deps.appendLine(
        `Imported-material policy update failed for ${key}: ${this.lastError}`
      );
    }
    this.postState();
  }

  /** Host-side file/dir picker for the documents zone. One dialog per kind:
   *  the native pickers on Linux and Windows cannot mix files and folders in
   *  a single dialog. */
  private async pickFiles(kind: "files" | "folder"): Promise<void> {
    const picked = await vscode.window.showOpenDialog({
      canSelectFiles: kind === "files",
      canSelectFolders: kind === "folder",
      canSelectMany: true,
      openLabel: "Add to project",
      title:
        kind === "files"
          ? "Select notes or files to bring into the project"
          : "Select folders to bring into the project",
      defaultUri: this.deps.workspaceRoot
        ? vscode.Uri.file(this.deps.workspaceRoot)
        : undefined,
    });
    if (!picked || !picked.length) {
      return;
    }
    const byPath = new Map(this.stagedFiles.map((item) => [item.path, item]));
    for (const uri of picked) {
      if (!byPath.has(uri.fsPath)) {
        byPath.set(uri.fsPath, { path: uri.fsPath, build_policy: "do_not_build" });
      }
    }
    this.stagedFiles = Array.from(byPath.values());
    this.postState();
  }

  /** Prefetch a pasted share link and resolve its staged row to
   *  ok/unsupported/error — the same fetch-on-add the wizard runs, so the
   *  daemon's prefetch cache already holds the payload when Import commits. */
  private async addShareLink(url: string): Promise<void> {
    const trimmed = url.trim();
    if (!trimmed || this.stagedLinks.some((row) => row.url === trimmed)) {
      return;
    }
    this.stagedLinks = [
      ...this.stagedLinks,
      { url: trimmed, status: "fetching", build_policy: "do_not_build" },
    ];
    this.postState();
    let patch: Partial<ShareLinkRow>;
    try {
      const result = await this.client.prefetchShareLink(trimmed);
      patch = {
        status: result.status === "ok" ? "ok" : result.status === "unsupported" ? "unsupported" : "error",
        title: result.title ?? undefined,
        source: result.source ?? undefined,
        error: result.error ?? undefined,
      };
    } catch (error) {
      patch = {
        status: "error",
        error: error instanceof Error ? error.message : String(error),
      };
    }
    this.stagedLinks = this.stagedLinks.map((row) =>
      row.url === trimmed ? { ...row, ...patch } : row
    );
    this.postState();
  }

  private async commitFiles(): Promise<void> {
    if (this.busy || !this.stagedFiles.length) {
      return;
    }
    this.busy = "import_files";
    this.postState();
    let notice = "";
    let landed: string[] = [];
    const requestId = randomUUID();
    const polling = this.pollImportProgress(requestId);
    try {
      const outcome = await this.client.importLiteratureMaterial({
        paths: this.stagedFiles.map(({ path, build_policy }) => ({
          path,
          build_policy,
        })),
        client_request_id: requestId,
      });
      landed = (outcome.files ?? []).map((row) => row.path);
      const copied = outcome.files?.length ?? 0;
      // Skipped rows stay staged, carrying the backend's per-item reason, so
      // the user sees exactly which paths failed and why.
      const skipped = new Map(
        (outcome.skipped ?? []).map((row) => [row.path, row.error])
      );
      this.stagedFiles = this.stagedFiles
        .filter((row) => skipped.has(row.path))
        .map((row) => ({ ...row, error: skipped.get(row.path) }));
      const parts = [
        copied
          ? `Imported ${copied} item${copied === 1 ? "" : "s"}. Each import created a draft target.`
          : "",
        skipped.size ? `${skipped.size} could not be imported.` : "",
      ].filter(Boolean);
      notice = parts.join(" ") || "Nothing was imported.";
      this.lastError = "";
    } catch (error) {
      this.lastError = error instanceof Error ? error.message : String(error);
      this.deps.appendLine(`Document import failed: ${this.lastError}`);
    }
    polling.stop();
    this.busy = null;
    await this.refresh(notice, landed);
  }

  private async commitLinks(): Promise<void> {
    const ready = this.stagedLinks.filter((row) => row.status === "ok");
    if (this.busy || !ready.length) {
      return;
    }
    this.busy = "import_links";
    this.postState();
    let notice = "";
    let landed: string[] = [];
    const requestId = randomUUID();
    const polling = this.pollImportProgress(requestId);
    try {
      const outcome = await this.client.importLiteratureMaterial({
        share_links: ready.map((row) => ({
          url: row.url,
          build_policy: row.build_policy,
        })),
        client_request_id: requestId,
      });
      const rows = outcome.transcripts ?? [];
      landed = rows
        .filter((row) => row.status === "imported")
        .map((row) => row.share_url);
      const imported = rows.filter((row) => row.status === "imported").length;
      const duplicate = rows.filter((row) => row.status === "duplicate").length;
      const failed = rows.filter(
        (row) => row.status === "failed" || row.status === "unsupported"
      ).length;
      const parts = [
        imported
          ? `Imported ${imported} conversation${imported === 1 ? "" : "s"}. Each import created a draft target.`
          : "",
        duplicate ? `${duplicate} already imported.` : "",
        failed ? `${failed} failed.` : "",
      ].filter(Boolean);
      notice = parts.join(" ") || "Nothing was imported.";
      // Drop the committed rows; per-link failures stay staged with their
      // reason. Outcome rows carry the canonical URL in share_url, so the
      // staged rows (keyed by the URL as typed) match on input_url.
      const failures = new Map(
        rows
          .filter((row) => row.status === "failed" || row.status === "unsupported")
          .map((row) => [row.input_url ?? row.share_url, row.error ?? "import failed"])
      );
      this.stagedLinks = this.stagedLinks
        .filter((row) => row.status !== "ok" || failures.has(row.url))
        .map((row) =>
          failures.has(row.url)
            ? { ...row, status: "error" as const, error: failures.get(row.url) }
            : row
        );
      this.lastError = "";
    } catch (error) {
      this.lastError = error instanceof Error ? error.message : String(error);
      this.deps.appendLine(`Share-link import failed: ${this.lastError}`);
    }
    polling.stop();
    this.busy = null;
    await this.refresh(notice, landed);
  }

  /** Follow the daemon's import snapshot while a commit is open, posting each
   *  count to the staged row it belongs to. Only a snapshot stamped with this
   *  commit's request id is ours. */
  private pollImportProgress(requestId: string): { stop(): void } {
    let stopped = false;
    const interval = this.deps.pollIntervalMs ?? IMPORT_POLL_INTERVAL_MS;
    const loop = async () => {
      while (!stopped) {
        await new Promise((resolve) => {
          const timer = setTimeout(resolve, interval);
          (timer as unknown as { unref?: () => void }).unref?.();
        });
        if (stopped || !this.hasPanel) {
          return;
        }
        let progress;
        try {
          progress = await this.client.importProgress();
        } catch {
          continue;
        }
        if (
          !progress?.active
          || progress.client_request_id !== requestId
          || typeof progress.path !== "string"
          || typeof progress.done_items !== "number"
          || typeof progress.total_items !== "number"
        ) {
          continue;
        }
        this.post("import_progress", {
          key: progress.path,
          done: progress.done_items,
          total: progress.total_items,
        });
      }
    };
    void loop();
    return { stop: () => { stopped = true; } };
  }

  /** The one delete on this panel: one named imported row, confirmed first.
   *  Deletes the copy under the import folder and its manifest row; the seed
   *  target goes with it only while still untouched. */
  private async removeImported(message: any): Promise<void> {
    const kind = message.kind === "transcript" ? "transcript" : "document";
    const key = String(message.key ?? "").trim();
    if (!key || this.busy) {
      return;
    }
    const label = String(message.label ?? "") || key;
    const confirm = await vscode.window.showWarningMessage(
      removeImportConfirmation(kind, label),
      { modal: true },
      "Remove"
    );
    if (confirm !== "Remove") {
      return;
    }
    let notice = "";
    try {
      await this.client.removeImportedMaterial(kind, key);
      notice = `Removed ${label}.`;
      this.lastError = "";
    } catch (error) {
      this.lastError = error instanceof Error ? error.message : String(error);
      this.deps.appendLine(`Import removal failed for ${key}: ${this.lastError}`);
    }
    await this.refresh(notice);
  }

  private async registerPapers(message: any): Promise<void> {
    if (this.busy) {
      return;
    }
    const relevance = String(message.relevance ?? "").trim();
    const lines: string[] = Array.isArray(message.lines)
      ? message.lines.map((line: unknown) => String(line ?? "").trim()).filter(Boolean)
      : [];
    const papers = lines.map((line) => ({
      identifiers: line
        .split(",")
        .map((token) => token.trim())
        .filter(Boolean),
      relevance,
    }));
    if (!papers.length || !relevance) {
      this.post("register_result", {
        ok: false,
        summary: "Provide at least one identifier line and a relevance note.",
      });
      return;
    }
    this.busy = "register";
    this.postState();
    try {
      const outcome = await this.client.registerPapers(papers);
      const errorLines = (outcome.errors ?? []).map(
        (entry) => `${entry.identifier}: ${entry.error}`
      );
      this.post("register_result", {
        ok: (outcome.error_count ?? 0) === 0,
        summary:
          `Registered ${outcome.count ?? 0} paper${(outcome.count ?? 0) === 1 ? "" : "s"}.` +
          (errorLines.length ? ` ${errorLines.length} failed.` : ""),
        errors: errorLines,
      });
      this.lastError = "";
    } catch (error) {
      const detail = error instanceof Error ? error.message : String(error);
      this.deps.appendLine(`Paper registration failed: ${detail}`);
      this.post("register_result", { ok: false, summary: detail });
    }
    this.busy = null;
    await this.refresh();
  }

  /** Open a catalog paper's downloaded PDF with the configured host opener. Only paths the
   *  current catalog projection itself reported are honored — the webview
   *  cannot steer this at arbitrary files. An opener failure is reported rather
   *  than swallowed: the click otherwise looks like it did nothing. */
  private async openLocalPdf(path: string, page?: number): Promise<void> {
    const known = (this.statePayload?.papers ?? []).some(
      (paper) => paper.local_pdf && paper.local_pdf === path
    );
    if (!known) {
      const refusal =
        `Refused to open ${path}: no paper in the current literature catalog ` +
        "reports it as its downloaded PDF.";
      this.deps.appendLine(refusal);
      vscode.window.showWarningMessage(refusal);
      return;
    }
    if (!this.deps.openPdf) {
      const unavailable = "The OpenPhysics PDF opener is unavailable.";
      this.deps.appendLine(unavailable);
      vscode.window.showErrorMessage(unavailable);
      return;
    }
    this.deps.appendLine(`Opening PDF: ${path}${page === undefined ? "" : ` at page ${page}`}.`);
    try {
      await this.deps.openPdf(path, page);
    } catch (error) {
      const failure = `Could not open PDF: ${path} — ${error instanceof Error ? error.message : String(error)}`;
      this.deps.appendLine(failure);
      vscode.window.showErrorMessage(failure);
    }
  }

  /** Open one of the current catalog's own external links. The permitted set is
   *  rebuilt here from the identifiers `statePayload` reports and matched by
   *  exact string equality, so the webview can name a paper the catalog already
   *  lists and nothing else — concatenating a webview-supplied identifier into a
   *  URL template would reintroduce the hole this closes. */
  private async openExternalUrl(url: string): Promise<void> {
    if (!this.permittedExternalUrls().has(url)) {
      const refusal =
        `Refused to open ${url}: it is not a link the current literature ` +
        "catalog reports.";
      this.deps.appendLine(refusal);
      vscode.window.showWarningMessage(refusal);
      return;
    }
    await this.handOffToTheOs(vscode.Uri.parse(url), url);
  }

  /** Every external URL the current catalog projection addresses. */
  private permittedExternalUrls(): Set<string> {
    const permitted = new Set<string>();
    for (const paper of this.statePayload?.papers ?? []) {
      const ids = paper.identifiers;
      if (ids?.arxiv_id) {
        permitted.add(arxivAbsUrl(ids.arxiv_id));
      }
      if (ids?.doi) {
        permitted.add(doiUrl(ids.doi));
      }
      if (ids?.inspire_texkey) {
        permitted.add(inspireLiteratureUrl(ids.inspire_texkey));
      }
    }
    return permitted;
  }

  /** Hand a target to `vscode.env.openExternal` and leave a breadcrumb.
   *
   *  The line goes out on every *attempt*, not only on failure: `openExternal`
   *  can return true while the OS opener dies afterwards, which is undetectable
   *  from the return value, and without a breadcrumb such a failure leaves no
   *  trace at all. */
  private async handOffToTheOs(target: vscode.Uri, described: string): Promise<void> {
    this.deps.appendLine(`Opening ${described} externally.`);
    let opened = false;
    try {
      opened = await vscode.env.openExternal(target);
    } catch (error) {
      this.deps.appendLine(
        `Opening ${described} failed: ${error instanceof Error ? error.message : String(error)}`
      );
    }
    if (!opened) {
      vscode.window.showErrorMessage(
        `Could not open ${described} — no application on this machine opened it.`
      );
    }
  }

  protected renderHtml(webview: vscode.Webview): string {
    const scriptNonce = nonce();
    const katex = smartFieldKatexAssets(this.deps.context, webview);
    const smartFieldSrc = smartFieldScriptUri(this.deps.context, webview).toString();
    return /* html */ `
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${scriptNonce}'; style-src 'unsafe-inline' ${webview.cspSource}; font-src ${webview.cspSource} data:;" />
  <link rel="stylesheet" href="${katex.cssHref}" />
  <style>
    ${baseStyles()}
    ${listRowStyles()}
    .op-row.reference-focus { outline: 1px solid var(--vscode-focusBorder); outline-offset: -1px; }
    .panel { padding: 10px 12px; }
    .zone { border: 1px solid var(--vscode-panel-border, rgba(127,127,127,0.25)); border-radius: 6px; padding: 10px 12px; margin: 0 0 12px; }
    .zone-title { font-weight: 700; font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; color: var(--vscode-descriptionForeground); margin-bottom: 6px; }
    .zone .field-row { display: flex; gap: 6px; align-items: center; margin: 6px 0; }
    .zone .field-row input { flex: 1; font-size: 12px; padding: 3px 6px; }
    .zone textarea { width: 100%; box-sizing: border-box; min-height: 3.2em; resize: vertical; font-size: 12px; font-family: var(--vscode-editor-font-family, monospace); }
    .zone .hint { color: var(--vscode-descriptionForeground); font-size: 11px; margin: 2px 0 6px; }
    .zone .zone-result { font-size: 12px; margin-top: 6px; }
    .zone .zone-result.ok { color: var(--vscode-descriptionForeground); }
    .zone .zone-result.bad { color: var(--vscode-errorForeground); }
    .zone .zone-actions { margin-top: 8px; display: flex; gap: 6px; align-items: center; }
    .notice { color: var(--vscode-descriptionForeground); font-size: 12px; margin: 0 0 8px; }
    .error-line { color: var(--vscode-errorForeground); font-size: 12px; margin: 0 0 8px; }
    .empty-note { color: var(--vscode-descriptionForeground); font-size: 12px; padding: 8px 0; }
    .imported { margin-top: 16px; }
    .imported h3 { font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; color: var(--vscode-descriptionForeground); }
    .imported .op-row-kind { color: var(--vscode-descriptionForeground); flex: none; }
    .toolbar .spacer { flex: 1; }
    .toolbar button.active { border-color: var(--vscode-focusBorder); }
    .catalog-search { font-size: 12px; padding: 2px 6px; min-width: 8em; max-width: 16em; }
    .catalog-sort { display: inline-flex; align-items: center; gap: 4px; font-size: 12px; }
    .catalog-sort select { font-size: 12px; }
    .op-link-action[disabled] { color: var(--vscode-disabledForeground, var(--vscode-descriptionForeground)); cursor: default; }
    .op-link-action[disabled]:hover { text-decoration: none; }
  </style>
</head>
<body>
  <div class="toolbar">
    <button id="btnRegister" class="secondary">Register papers…</button>
    <button id="btnDocs" class="secondary">Import documents…</button>
    <button id="btnShare" class="secondary">Add share link…</button>
    <span class="spacer"></span>
    <input id="catalogSearch" class="catalog-search" type="search" placeholder="Search" aria-label="Search the catalog" />
    <label class="catalog-sort"><span class="muted">Sort</span>
      <select id="catalogSort" aria-label="Sort the catalog">
        ${CATALOG_SORT_OPTIONS.map(
          (option) => `<option value="${option.value}">${option.label}</option>`
        ).join("")}
      </select>
    </label>
    <span class="muted" id="countLine"></span>
    <button id="btnRefresh" class="secondary" title="Reload the catalog">Refresh</button>
  </div>
  <div class="panel">
    <div id="errorLine" class="error-line" hidden></div>
    <div id="noticeLine" class="notice" hidden></div>

    <div id="zoneRegister" class="zone" hidden>
      <div class="zone-title">Register papers</div>
      <div class="hint">One paper per line; aliases for the same paper comma-separated (INSPIRE texkey, arXiv id, DOI). New rows take the project's default build policy.</div>
      <textarea id="registerIds" placeholder="hep-th/9407087\nSeiberg:1994pq, hep-th/9408099"></textarea>
      <div class="field-row"><input id="registerRelevance" type="text" placeholder="Why these papers matter to the project (required)" /></div>
      <div class="zone-actions">
        <button id="registerGo">Register</button>
        <span id="registerBusy" class="muted" hidden>Registering…</span>
      </div>
      <div id="registerResult" class="zone-result" hidden></div>
    </div>

    <div id="zoneDocs" class="zone" hidden>
      <div class="zone-title">Import documents</div>
      <div class="hint">Copies into the project's import folder; each item seeds a draft target. Set the build-upon stance before importing.</div>
      <div class="zone-actions">
        <button id="docsAddFiles" class="secondary">Add files…</button>
        <button id="docsAddFolder" class="secondary">Add folders…</button>
      </div>
      <div id="stagedFiles"></div>
      <div class="zone-actions">
        <button id="docsImport">Import</button>
        <span id="docsBusy" class="muted" hidden>Importing…</span>
      </div>
    </div>

    <div id="zoneShare" class="zone" hidden>
      <div class="zone-title">Add AI chat share links</div>
      <div class="hint">Paste a ChatGPT or Claude share link; the conversation is fetched on add and imported as a transcript. Set the build-upon stance before importing.</div>
      <div class="field-row">
        <input id="shareInput" type="text" placeholder="https://chatgpt.com/share/…" />
        <button id="shareAdd" class="secondary">Add</button>
      </div>
      <div id="stagedLinks"></div>
      <div class="zone-actions">
        <button id="shareImport">Import</button>
        <span id="shareBusy" class="muted" hidden>Importing…</span>
      </div>
    </div>

    <div id="disabledNote" class="empty-note" hidden>
      The literature capability is disabled for this project, so there is no
      paper catalog. Documents and chat transcripts can still be imported
      above; enable literature in Settings → Capabilities to register papers.
    </div>
    <div id="catalog"></div>

    <div id="importedSection" class="imported" hidden>
      <h3>Imported material</h3>
      <div id="importedList"></div>
    </div>
  </div>
  <script nonce="${scriptNonce}" src="${katex.scriptSrc}"></script>
  <script nonce="${scriptNonce}" src="${smartFieldSrc}"></script>
  <script nonce="${scriptNonce}">${listRowClientScript()}</script>
  <script nonce="${scriptNonce}">
    const vscode = acquireVsCodeApi();
    if (window.OPSmartField) { window.OPSmartField.init(vscode); }
    const BUILD_UPON_EXPLANATION = ${JSON.stringify(BUILD_UPON_EXPLANATION).replace(/</g, "\\u003c")};
    const PDF_NOT_DOWNLOADED = ${JSON.stringify(PDF_NOT_DOWNLOADED).replace(/</g, "\\u003c")};
    const SOURCE_LABELS = { chatgpt: 'ChatGPT', claude: 'Claude' };
    let last = { payload: null, stagedFiles: [], stagedLinks: [], busy: null, error: '', notice: '', query: '', sort: '' };
    const expanded = new Set();

    const el = (id) => document.getElementById(id);
    const zones = { register: el('zoneRegister'), docs: el('zoneDocs'), share: el('zoneShare') };
    let openZone = null;

    function toggleZone(name) {
      openZone = openZone === name ? null : name;
      for (const key of Object.keys(zones)) {
        zones[key].hidden = key !== openZone;
      }
      el('btnRegister').classList.toggle('active', openZone === 'register');
      el('btnDocs').classList.toggle('active', openZone === 'docs');
      el('btnShare').classList.toggle('active', openZone === 'share');
    }
    el('btnRegister').addEventListener('click', () => toggleZone('register'));
    el('btnDocs').addEventListener('click', () => toggleZone('docs'));
    el('btnShare').addEventListener('click', () => toggleZone('share'));
    el('btnRefresh').addEventListener('click', () => vscode.postMessage({ type: 'refresh' }));

    // Browse state lives on the host, which owns the filter/sort rules; the
    // input keeps its own value across the state repost so typing is not
    // interrupted by the render it triggers.
    let browseTimer = null;
    function sendBrowse() {
      vscode.postMessage({
        type: 'browse',
        query: el('catalogSearch').value,
        sort: el('catalogSort').value,
      });
    }
    el('catalogSearch').addEventListener('input', () => {
      clearTimeout(browseTimer);
      browseTimer = setTimeout(sendBrowse, 120);
    });
    el('catalogSort').addEventListener('change', sendBrowse);

    el('registerGo').addEventListener('click', () => {
      vscode.postMessage({
        type: 'register_papers',
        lines: el('registerIds').value.split('\\n'),
        relevance: el('registerRelevance').value,
      });
    });
    el('docsAddFiles').addEventListener('click', () => vscode.postMessage({ type: 'pick_files', kind: 'files' }));
    el('docsAddFolder').addEventListener('click', () => vscode.postMessage({ type: 'pick_files', kind: 'folder' }));
    el('docsImport').addEventListener('click', () => vscode.postMessage({ type: 'commit_files' }));
    el('shareImport').addEventListener('click', () => vscode.postMessage({ type: 'commit_links' }));
    el('shareAdd').addEventListener('click', submitShareLink);
    el('shareInput').addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') { ev.preventDefault(); submitShareLink(); }
    });
    function submitShareLink() {
      const input = el('shareInput');
      if (!input.value.trim()) { return; }
      vscode.postMessage({ type: 'add_share_link', url: input.value });
      input.value = '';
    }

    function policySwitch(checked, ariaLabel, onChange) {
      return OPListRow.buildSwitch({
        checked,
        ariaLabel,
        title: BUILD_UPON_EXPLANATION,
        onChange,
      });
    }

    function metaText(paper) {
      const bits = [];
      if (paper.paper_key) { bits.push(paper.paper_key); }
      bits.push('tier ' + paper.tier);
      if (paper.tags && paper.tags.length) { bits.push(paper.tags.join(', ')); }
      if (paper.publication_year) { bits.push(String(paper.publication_year)); }
      return bits.join(' · ');
    }

    function detailLine(parent, label, node) {
      const line = document.createElement('div');
      line.className = 'op-detail-line';
      if (label) {
        const tag = document.createElement('span');
        tag.className = 'muted';
        tag.textContent = label + ': ';
        line.appendChild(tag);
      }
      line.appendChild(node);
      parent.appendChild(line);
      return line;
    }

    function textSpan(text) {
      const span = document.createElement('span');
      span.textContent = text;
      return span;
    }

    /** A span of prose the researcher wrote: rendered through the shared
     *  renderer, with the literal text standing in when the runtime is absent. */
    function texSpan(text) {
      const span = textSpan(text);
      if (window.OPSmartField) { window.OPSmartField.renderTexInto(span, text); }
      return span;
    }

    ${PAPER_LINK_SCRIPT}

    /* An external link the host opens. A bare anchor is a same-frame
       navigation, which the VS Code host CSP blocks with its frame-src
       directive, so every external open goes webview -> postMessage -> host ->
       vscode.env.openExternal. The href is kept
       for hover and copy; the click is handled here. */
    function externalLink(text, href) {
      const link = document.createElement('a');
      link.textContent = text;
      link.href = href;
      link.title = href;
      link.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        vscode.postMessage({ type: 'open_url', url: href });
      });
      return link;
    }

    function renderCatalog() {
      const host = el('catalog');
      host.innerHTML = '';
      const payload = last.payload;
      el('disabledNote').hidden = !payload || payload.enabled !== false;
      if (!payload || payload.enabled === false) { return; }
      const papers = payload.papers || [];
      if (!papers.length) {
        const note = document.createElement('div');
        note.className = 'empty-note';
        // An empty catalog and a search that matched nothing need different
        // answers: only the first is solved by registering a paper.
        note.textContent = payload.count
          ? 'No papers match this search.'
          : 'No papers registered yet. Use "Register papers…" to add them by identifier.';
        host.appendChild(note);
        return;
      }
      const list = document.createElement('div');
      list.className = 'op-list';
      list.appendChild(OPListRow.buildCaption({ infoTitle: BUILD_UPON_EXPLANATION }));
      for (const paper of papers) {
        list.appendChild(paperRow(paper));
      }
      host.appendChild(list);
    }

    // Always rendered, disabled until the PDF is on disk: the affordance
    // present-but-inert says the paper has one and how to get it, where an
    // absent button said nothing at all.
    function openPdfButton(paper, label) {
      const btn = document.createElement('button');
      btn.className = 'op-link-action';
      btn.textContent = label;
      if (paper.local_pdf) {
        btn.title = 'Open the downloaded PDF';
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          vscode.postMessage({ type: 'open_pdf', path: paper.local_pdf });
        });
      } else {
        btn.disabled = true;
        btn.title = PDF_NOT_DOWNLOADED;
      }
      return btn;
    }

    function paperRow(paper) {
      const row = document.createElement('div');
      row.className = 'op-row';
      row.dataset.paperKey = paper.paper_key;
      if (last.focusedPaperKey === paper.paper_key) { row.classList.add('reference-focus'); }
      if (expanded.has(paper.paper_key)) { row.classList.add('expanded'); }

      const toggleCell = document.createElement('div');
      toggleCell.className = 'op-row-toggle';
      toggleCell.appendChild(policySwitch(
        paper.build_policy === 'buildable',
        'Build upon ' + (paper.title || paper.paper_key),
        (on) => vscode.postMessage({
          type: 'set_build_policy',
          identifier: paper.paper_key,
          build_policy: on ? 'buildable' : 'do_not_build',
        })
      ));
      row.appendChild(toggleCell);

      const main = document.createElement('div');
      main.className = 'op-row-main';
      const head = document.createElement('div');
      head.className = 'op-row-head';
      const chevron = document.createElement('span');
      chevron.className = 'op-row-chevron';
      chevron.textContent = '▸';
      head.appendChild(chevron);
      const title = document.createElement('span');
      title.className = 'op-row-title';
      title.textContent = paper.title || paper.paper_key;
      title.title = paper.title || paper.paper_key;
      head.appendChild(title);
      const actions = document.createElement('span');
      actions.className = 'op-row-hover-actions';
      actions.appendChild(openPdfButton(paper, 'open'));
      head.appendChild(actions);
      main.appendChild(head);

      const meta = document.createElement('div');
      meta.className = 'op-row-meta';
      meta.textContent = metaText(paper);
      main.appendChild(meta);

      main.appendChild(paperDetail(paper));
      row.appendChild(main);

      OPListRow.wireExpand(row, head, (isOpen) => {
        if (isOpen) { expanded.add(paper.paper_key); }
        else { expanded.delete(paper.paper_key); }
      });
      return row;
    }

    function paperDetail(paper) {
      const detail = document.createElement('div');
      detail.className = 'op-row-detail';
      const authors = (paper.first_three_authors || []).join(', ');
      const extra = paper.author_count > (paper.first_three_authors || []).length
        ? ' +' + (paper.author_count - paper.first_three_authors.length) + ' more'
        : '';
      if (authors) {
        detailLine(detail, '', textSpan(authors + extra + (paper.publication_year ? ' · ' + paper.publication_year : '')));
      }
      const ids = paper.identifiers || {};
      const idLine = document.createElement('span');
      let first = true;
      const sep = () => { if (!first) { idLine.appendChild(textSpan(' · ')); } first = false; };
      if (ids.arxiv_id) {
        sep();
        idLine.appendChild(externalLink('arXiv ' + ids.arxiv_id, arxivAbsUrl(ids.arxiv_id)));
      }
      if (ids.doi) {
        sep();
        idLine.appendChild(externalLink('doi ' + ids.doi, doiUrl(ids.doi)));
      }
      if (ids.inspire_texkey) {
        sep();
        idLine.appendChild(externalLink(ids.inspire_texkey, inspireLiteratureUrl(ids.inspire_texkey)));
      }
      if (!first) { detailLine(detail, '', idLine); }
      if (paper.relevance) {
        detailLine(detail, 'Relevance', texSpan(paper.relevance));
      }
      detailLine(detail, '', openPdfButton(paper, 'Open PDF'));
      return detail;
    }

    function stagedFileRow(row) {
      const item = document.createElement('div');
      item.className = 'op-row';
      item.dataset.importKey = row.path;
      const toggleCell = document.createElement('div');
      toggleCell.className = 'op-row-toggle';
      toggleCell.appendChild(policySwitch(
        row.build_policy === 'buildable',
        'Build upon ' + row.path,
        (on) => vscode.postMessage({
          type: 'set_staged_file_policy',
          path: row.path,
          build_policy: on ? 'buildable' : 'do_not_build',
        })
      ));
      item.appendChild(toggleCell);
      const main = document.createElement('div');
      main.className = 'op-row-main';
      const head = document.createElement('div');
      head.className = 'op-row-head';
      const title = document.createElement('span');
      title.className = 'op-row-title';
      const code = document.createElement('code');
      code.textContent = row.path;
      code.title = row.path;
      title.appendChild(code);
      head.appendChild(title);
      const remove = document.createElement('button');
      remove.className = 'op-row-remove';
      remove.textContent = '✕';
      remove.title = 'Remove this item';
      remove.addEventListener('click', () => vscode.postMessage({ type: 'remove_staged_file', path: row.path }));
      head.appendChild(remove);
      main.appendChild(head);
      if (row.error) {
        const err = document.createElement('div');
        err.className = 'op-row-error';
        err.textContent = row.error;
        main.appendChild(err);
      }
      item.appendChild(main);
      return item;
    }

    function stagedLinkRow(row) {
      const item = document.createElement('div');
      item.className = 'op-row';
      item.dataset.importKey = row.url;
      const toggleCell = document.createElement('div');
      toggleCell.className = 'op-row-toggle';
      // A failed or unsupported link can never import, so it carries no
      // stance; the empty cell keeps the grid.
      if (row.status === 'ok' || row.status === 'fetching') {
        toggleCell.appendChild(policySwitch(
          row.build_policy === 'buildable',
          'Build upon ' + (row.title || row.url),
          (on) => vscode.postMessage({
            type: 'set_staged_link_policy',
            url: row.url,
            build_policy: on ? 'buildable' : 'do_not_build',
          })
        ));
      }
      item.appendChild(toggleCell);

      const main = document.createElement('div');
      main.className = 'op-row-main';
      const head = document.createElement('div');
      head.className = 'op-row-head';
      const status = document.createElement('span');
      status.className = 'op-row-status ' + (
        row.status === 'ok' ? 'ok' : row.status === 'fetching' ? 'pending' : 'bad'
      );
      status.textContent = row.status === 'ok' ? '✓' : row.status === 'fetching' ? '…' : '✗';
      head.appendChild(status);
      const title = document.createElement('span');
      title.className = 'op-row-title';
      title.textContent = row.status === 'ok' && row.title ? row.title : row.url;
      title.title = row.url;
      head.appendChild(title);
      if (row.source && SOURCE_LABELS[row.source]) {
        const source = document.createElement('span');
        source.className = 'muted';
        source.textContent = SOURCE_LABELS[row.source];
        head.appendChild(source);
      }
      const remove = document.createElement('button');
      remove.className = 'op-row-remove';
      remove.textContent = '✕';
      remove.title = 'Remove this link';
      remove.addEventListener('click', () => vscode.postMessage({ type: 'remove_staged_link', url: row.url }));
      head.appendChild(remove);
      main.appendChild(head);
      if (row.status === 'fetching') {
        const bar = document.createElement('div');
        bar.className = 'op-row-progress';
        const fill = document.createElement('div');
        fill.className = 'op-row-progress-fill';
        bar.appendChild(fill);
        main.appendChild(bar);
      } else if (row.status !== 'ok' && row.error) {
        const err = document.createElement('div');
        err.className = 'op-row-error';
        err.textContent = row.error;
        main.appendChild(err);
      }
      item.appendChild(main);
      return item;
    }

    function renderStaged() {
      const filesHost = el('stagedFiles');
      filesHost.innerHTML = '';
      if (last.stagedFiles.length) {
        const list = document.createElement('div');
        list.className = 'op-list';
        list.appendChild(OPListRow.buildCaption({ infoTitle: BUILD_UPON_EXPLANATION }));
        for (const row of last.stagedFiles) { list.appendChild(stagedFileRow(row)); }
        filesHost.appendChild(list);
      } else {
        const note = document.createElement('div');
        note.className = 'op-row-empty';
        note.textContent = 'No files staged yet.';
        filesHost.appendChild(note);
      }

      const linksHost = el('stagedLinks');
      linksHost.innerHTML = '';
      if (last.stagedLinks.length) {
        const list = document.createElement('div');
        list.className = 'op-list';
        list.appendChild(OPListRow.buildCaption({ infoTitle: BUILD_UPON_EXPLANATION }));
        for (const row of last.stagedLinks) { list.appendChild(stagedLinkRow(row)); }
        linksHost.appendChild(list);
      }

      // One host-side operation at a time: every zone's action gates on any
      // busy state, not just its own, so a click during another zone's run
      // cannot become a silent no-op.
      const anyBusy = !!last.busy;
      const readyLinks = last.stagedLinks.filter((row) => row.status === 'ok').length;
      const literatureEnabled = !!(last.payload && last.payload.enabled);
      el('docsImport').disabled = !last.stagedFiles.length || anyBusy;
      el('docsBusy').hidden = last.busy !== 'import_files';
      el('shareImport').disabled = !readyLinks || anyBusy;
      el('shareBusy').hidden = last.busy !== 'import_links';
      el('registerGo').disabled = anyBusy || !literatureEnabled;
      el('registerGo').title = literatureEnabled ? '' : 'The literature capability is disabled for this project.';
      el('registerBusy').hidden = last.busy !== 'register';
    }

    function importedRow(kindLabel, name, tooltip, row, kind, key) {
      const item = document.createElement('div');
      item.className = 'op-row';
      item.dataset.importKey = key;
      const toggleCell = document.createElement('div');
      toggleCell.className = 'op-row-toggle';
      toggleCell.appendChild(policySwitch(
        row.build_policy === 'buildable',
        'Build upon ' + name,
        (on) => vscode.postMessage({
          type: 'set_imported_policy',
          kind: kind,
          key: key,
          build_policy: on ? 'buildable' : 'do_not_build',
        })
      ));
      item.appendChild(toggleCell);
      const main = document.createElement('div');
      main.className = 'op-row-main';
      const head = document.createElement('div');
      head.className = 'op-row-head';
      const kindTag = document.createElement('span');
      kindTag.className = 'op-row-kind';
      kindTag.textContent = kindLabel;
      head.appendChild(kindTag);
      const title = document.createElement('span');
      title.className = 'op-row-title';
      title.textContent = name;
      title.title = tooltip;
      head.appendChild(title);
      // The same glyph as a staged row's, at the same place — there it drops
      // a row from the list, here it removes the copy from the project, so
      // the host confirms by name before anything is deleted.
      const remove = document.createElement('button');
      remove.className = 'op-row-remove';
      remove.textContent = '✕';
      remove.title = 'Remove from project…';
      // One host-side operation at a time, like the zone actions above.
      remove.disabled = !!last.busy;
      remove.addEventListener('click', () => vscode.postMessage({ type: 'remove_imported', kind, key, label: name }));
      head.appendChild(remove);
      main.appendChild(head);
      item.appendChild(main);
      return item;
    }

    function findImportRow(key) {
      for (const row of document.querySelectorAll('[data-import-key]')) {
        if (row.dataset.importKey === key) { return row; }
      }
      return null;
    }

    function renderImported() {
      const payload = last.payload;
      const section = el('importedSection');
      const host = el('importedList');
      host.innerHTML = '';
      const files = (payload && payload.files) || [];
      const transcripts = ((payload && payload.transcripts) || [])
        .filter((row) => row.status === 'imported');
      if (!files.length && !transcripts.length) {
        section.hidden = true;
        return;
      }
      section.hidden = false;
      const list = document.createElement('div');
      list.className = 'op-list';
      list.appendChild(OPListRow.buildCaption({ infoTitle: BUILD_UPON_EXPLANATION }));
      for (const row of files) {
        list.appendChild(importedRow('document', row.path, row.path, row, 'document', row.path));
      }
      for (const row of transcripts) {
        const kindLabel = (SOURCE_LABELS[row.source] || 'chat') + ' transcript';
        list.appendChild(importedRow(kindLabel, row.title || row.share_url, row.share_url, row, 'transcript', row.share_url));
      }
      host.appendChild(list);
    }

    function render() {
      const payload = last.payload;
      el('errorLine').hidden = !last.error;
      el('errorLine').textContent = last.error || '';
      el('noticeLine').hidden = !last.notice;
      el('noticeLine').textContent = last.notice || '';
      // The host arranges the rows, so the list length is what is on screen
      // and count is the whole catalog; they differ exactly when a search is
      // narrowing the list, which is when the user needs to be told so.
      const shown = payload && payload.papers ? payload.papers.length : 0;
      const total = payload ? payload.count : 0;
      el('countLine').textContent = payload && payload.enabled
        ? (shown === total
            ? (total === 1 ? '1 paper' : total + ' papers')
            : shown + ' of ' + total + ' papers')
        : '';
      // The controls read from host state like everything else here, so a
      // webview built fresh against a browse the host is still holding — a
      // reopened panel — shows the search that is actually narrowing the list
      // rather than an empty box above a filtered one. Both guards keep a
      // repost from clobbering what the user is mid-way through typing.
      if (el('catalogSearch').value !== last.query) { el('catalogSearch').value = last.query; }
      if (el('catalogSort').value !== last.sort) { el('catalogSort').value = last.sort; }
      renderCatalog();
      renderStaged();
      renderImported();
    }

    window.addEventListener('message', (event) => {
      const msg = event.data;
      if (msg?.type === 'state') {
        last = {
          payload: msg.payload,
          stagedFiles: msg.stagedFiles || [],
          stagedLinks: msg.stagedLinks || [],
          busy: msg.busy || null,
          error: msg.error || '',
          notice: msg.notice || '',
          query: msg.query || '',
          sort: msg.sort || '',
          focusedPaperKey: msg.focusedPaperKey || '',
        };
        if (last.focusedPaperKey) { expanded.add(last.focusedPaperKey); }
        render();
        // Rows a commit just landed flash once in their new place.
        for (const key of msg.landed || []) {
          const row = findImportRow(key);
          if (row) { OPListRow.flash(row); }
        }
      } else if (msg?.type === 'import_progress') {
        // A staged row draws its own copy as the files land.
        const row = findImportRow(msg.key);
        if (row) { OPListRow.setFill(row, msg.done, msg.total); }
      } else if (msg?.type === 'register_result') {
        const target = el('registerResult');
        target.hidden = false;
        target.className = 'zone-result ' + (msg.ok ? 'ok' : 'bad');
        target.textContent = [msg.summary].concat(msg.errors || []).join(' ');
        if (msg.ok) { el('registerIds').value = ''; }
      }
    });
    vscode.postMessage({ type: 'ready' });
  </script>
</body>
</html>`;
  }
}
