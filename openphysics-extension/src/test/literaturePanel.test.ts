// Importing the vscode double first installs the `require("vscode")` hook before
// literaturePanel (which imports vscode) loads below.
import { recorded, resetVscodeMock, responses } from "./vscodeMock";
import { LiteraturePanel, LiteraturePanelDeps } from "../panels/literaturePanel";
import { PDF_NOT_DOWNLOADED } from "../literatureCatalogView";

import { strict as assert } from "node:assert";
import { test } from "node:test";
import { JSDOM } from "jsdom";
import * as vscode from "vscode";
import { installKatexStub, mathSources } from "./katexStub";
import { installSmartFieldRuntime } from "./smartFieldRuntime";
import type { BackendClient } from "../backendClient";
import type { LiteraturePaperRow, LiteratureStatePayload } from "../types";

function paperRow(overrides: Partial<LiteraturePaperRow>): LiteraturePaperRow {
  return {
    paper_id: String(overrides.paper_key ?? "id"),
    paper_key: "Key:2020aaa",
    identifiers: { inspire_texkey: null, arxiv_id: null, doi: null },
    title: null,
    publication_year: null,
    tier: 1,
    build_policy: "do_not_build",
    eq_index_status: null,
    tags: [],
    relevance: null,
    folder: null,
    first_three_authors: [],
    author_count: 0,
    added_at: null,
    updated_at: null,
    local_pdf: null,
    ...overrides,
  };
}

function statePayload(papers: LiteraturePaperRow[]): LiteratureStatePayload {
  return { enabled: true, papers, count: papers.length, files: [], transcripts: [] };
}

/** Lines the panel wrote to its Output channel during the current mount. */
const logged: string[] = [];
const openedPdfs: Array<{ path: string; page?: number }> = [];

type PdfOpenerDeps = Pick<LiteraturePanelDeps, "pdfPageLookup" | "openPdf">;

/** A panel whose one read serves `payload`; nothing else is wired. */
function makePanel(payload: LiteratureStatePayload, pdfOpenerDeps: PdfOpenerDeps = {}): LiteraturePanel {
  openedPdfs.length = 0;
  const client = {
    getLiteratureState: async () => payload,
  } as unknown as BackendClient;
  return new LiteraturePanel({
    context: { extensionUri: vscode.Uri.file("/ext") } as unknown as vscode.ExtensionContext,
    client,
    workspaceRoot: undefined,
    openPdf: async (path, page) => { openedPdfs.push({ path, page }); },
    ...pdfOpenerDeps,
    appendLine: (line: string) => {
      logged.push(line);
    },
  });
}

function postsOfType(type: string): Array<Record<string, unknown>> {
  return recorded.posted.filter(
    (m): m is Record<string, unknown> => (m as { type?: string })?.type === type
  );
}

/** Open the panel, then mount its own HTML and run its inline scripts, so the
 *  markup and the runtime that binds it are exercised as a pair. */
async function mount(payload: LiteratureStatePayload, pdfOpenerDeps: PdfOpenerDeps = {}) {
  resetVscodeMock();
  logged.length = 0;
  const panel = makePanel(payload, pdfOpenerDeps);
  return mountOpened(panel);
}

/** Drive `panel.open()` and bind a webview to whatever HTML it produces. Split
 *  out so a reopen can be mounted against the same host instance. */
async function mountOpened(panel: LiteraturePanel) {
  await panel.open();
  const view = recorded.webviewPanels.at(-1)!;
  const dom = new JSDOM(String(view.webview.html), { runScripts: "outside-only" });
  const posted: Array<Record<string, unknown>> = [];
  (dom.window as unknown as Record<string, unknown>).acquireVsCodeApi = () => ({
    postMessage: (m: unknown) => posted.push({ ...(m as Record<string, unknown>) }),
  });
  installSmartFieldRuntime(dom);
  installKatexStub(dom);
  for (const script of dom.window.document.querySelectorAll("script")) {
    if (script.textContent && script.textContent.trim()) {
      dom.window.eval(script.textContent);
    }
  }
  const deliver = (data: unknown): void => {
    dom.window.dispatchEvent(new dom.window.MessageEvent("message", { data }));
  };
  // The webview's ready handshake flushes the host's queued state to it.
  view.__receive({ type: "ready" });
  deliver(postsOfType("state").at(-1));
  return {
    panel,
    doc: dom.window.document,
    posted,
    deliver,
    /** Drive a webview→host message and let the host's async work settle. */
    send: async (message: unknown) => {
      await view.__receive(message);
      await new Promise((resolve) => setImmediate(resolve));
    },
    /** Close the editor tab the way the user would, then reopen the panel and
     *  bind a fresh webview to it — the host instance survives. */
    reopen: async () => {
      view.dispose();
      dom.window.close();
      return mountOpened(panel);
    },
    close: () => dom.window.close(),
  };
}

function deferred<T>(): { promise: Promise<T>; resolve(value: T): void } {
  let resolve!: (value: T) => void;
  return {
    promise: new Promise<T>((next) => {
      resolve = next;
    }),
    resolve: (value) => resolve(value),
  };
}

// ---- imported material: the one remove, and the copy drawn as it lands ------

test("an imported row's remove asks by name and calls the route only on confirm", async () => {
  resetVscodeMock();
  const removed: string[] = [];
  let files = [{ path: "openphysics-imports/notes.md", build_policy: "do_not_build" as const }];
  const client = {
    getLiteratureState: async () => ({ ...statePayload([]), files }),
    removeImportedMaterial: async (kind: string, key: string) => {
      removed.push(`${kind}:${key}`);
      files = [];
      return { kind, key, target: "deleted" };
    },
  } as unknown as BackendClient;
  const panel = new LiteraturePanel({
    context: { extensionUri: vscode.Uri.file("/ext") } as unknown as vscode.ExtensionContext,
    client,
    workspaceRoot: undefined,
    appendLine: () => undefined,
  });
  const m = await mountOpened(panel);
  const row = m.doc.querySelector("#importedList [data-import-key]") as HTMLElement;
  assert.equal(row.dataset.importKey, "openphysics-imports/notes.md");
  const remove = row.querySelector(".op-row-remove") as HTMLButtonElement;
  assert.equal(remove.title, "Remove from project…");

  remove.click();
  const request = m.posted.at(-1)!;
  assert.equal(request.type, "remove_imported");
  assert.equal(request.kind, "document");
  assert.equal(request.key, "openphysics-imports/notes.md");

  responses.showWarningMessage.push(undefined);
  await m.send(request);
  const [prompt, options] = recorded.showWarningMessage.at(-1) as [string, { modal: boolean }];
  assert.ok(prompt.includes('"openphysics-imports/notes.md"'));
  assert.equal(options.modal, true);
  assert.deepEqual(removed, [], "a dismissed prompt deletes nothing");

  responses.showWarningMessage.push("Remove");
  await m.send(request);
  assert.deepEqual(removed, ["document:openphysics-imports/notes.md"]);
  m.deliver(postsOfType("state").at(-1));
  assert.equal(m.doc.querySelector("#importedList [data-import-key]"), null);
  m.close();
});

test("a commit draws each staged row as its files land, then flashes it in place", async () => {
  resetVscodeMock();
  const importing = deferred<Record<string, unknown>>();
  let requestId: string | undefined;
  let files: Array<{ path: string; build_policy: "buildable" | "do_not_build" }> = [];
  const client = {
    getLiteratureState: async () => ({ ...statePayload([]), files }),
    importLiteratureMaterial: async (payload: { client_request_id?: string }) => {
      requestId = payload.client_request_id;
      return importing.promise;
    },
    importProgress: async () =>
      requestId
        ? { active: true, client_request_id: requestId, path: "/home/a/derivations", done_items: 2, total_items: 4 }
        : { active: false },
  } as unknown as BackendClient;
  const panel = new LiteraturePanel({
    context: { extensionUri: vscode.Uri.file("/ext") } as unknown as vscode.ExtensionContext,
    client,
    workspaceRoot: undefined,
    appendLine: () => undefined,
    pollIntervalMs: 1,
  });
  const m = await mountOpened(panel);
  responses.showOpenDialog.push([vscode.Uri.file("/home/a/derivations")]);
  await m.send({ type: "pick_files", kind: "folder" });
  m.deliver(postsOfType("state").at(-1));
  const staged = m.doc.querySelector("#stagedFiles [data-import-key]") as HTMLElement;
  assert.equal(staged.dataset.importKey, "/home/a/derivations");

  const commit = m.send({ type: "commit_files" });
  await new Promise((resolve) => setTimeout(resolve, 30));
  const progress = postsOfType("import_progress").at(-1);
  assert.deepEqual(progress, { type: "import_progress", key: "/home/a/derivations", done: 2, total: 4 });
  m.deliver(progress);
  assert.ok(staged.classList.contains("op-row-fill"), "the staged row is its own progress bar");
  assert.equal(staged.style.getPropertyValue("--op-fill"), "50%");

  files = [{ path: "openphysics-imports/derivations", build_policy: "do_not_build" }];
  importing.resolve({ files, skipped: [], transcripts: [] });
  await commit;
  const state = postsOfType("state").at(-1)!;
  assert.deepEqual(state.landed, ["openphysics-imports/derivations"]);
  assert.equal(state.notice, "Imported 1 item. Each import created a draft target.");
  m.deliver(state);
  const landed = m.doc.querySelector("#importedList [data-import-key]") as HTMLElement;
  assert.equal(landed.dataset.importKey, "openphysics-imports/derivations");
  assert.ok(landed.classList.contains("op-flash"), "the landed row flashes once");
  m.close();
});

test("a conversation import reports its draft target", async () => {
  resetVscodeMock();
  const url = "https://example.test/share/chat";
  const client = {
    getLiteratureState: async () => statePayload([]),
    prefetchShareLink: async () => ({ status: "ok", title: "Chat" }),
    importProgress: async () => ({ active: false }),
    importLiteratureMaterial: async () => ({
      transcripts: [{ status: "imported", share_url: url }],
    }),
  } as unknown as BackendClient;
  const panel = new LiteraturePanel({
    context: { extensionUri: vscode.Uri.file("/ext") } as unknown as vscode.ExtensionContext,
    client,
    workspaceRoot: undefined,
    appendLine: () => undefined,
  });
  const m = await mountOpened(panel);
  try {
    await m.send({ type: "add_share_link", url });
    await m.send({ type: "commit_links" });
    assert.equal(postsOfType("state").at(-1)?.notice, "Imported 1 conversation. Each import created a draft target.");
  } finally {
    m.close();
  }
});

const FETCHED = paperRow({
  paper_key: "Maldacena:1997re",
  title: "The Large N Limit of Superconformal Field Theories",
  tier: 2,
  local_pdf: "/projects/demo/literature/Maldacena_1997re/paper.pdf",
});

const CATALOG_ONLY = paperRow({
  paper_key: "Parke:1986gb",
  title: "An Amplitude for n Gluon Scattering",
  tier: 1,
  local_pdf: null,
});

test("registered prose references open only the catalog-reported PDF without creating a panel", async () => {
  resetVscodeMock();
  const panel = makePanel(statePayload([FETCHED]));
  await panel.openReference("Maldacena:1997re");
  await panel.openReference("Maldacena:1997re:main.tex:21-24:eq:action");
  assert.deepEqual(openedPdfs, [{ path: FETCHED.local_pdf, page: undefined }, { path: FETCHED.local_pdf, page: undefined }]);
  assert.deepEqual(recorded.openExternal, []);
  assert.deepEqual(recorded.webviewPanels, [], "PDF navigation leaves the graph or inspector tab in place");
});

test("unknown keys, paths, and URLs never navigate through a prose reference", async () => {
  resetVscodeMock();
  const panel = makePanel(statePayload([FETCHED]));
  for (const reference of ["Maldacena:1997", "Other:2020aaa:main.tex:2", "/etc/shadow", "https://example.invalid/paper.pdf"]) {
    await panel.openReference(reference);
  }
  assert.deepEqual(recorded.openExternal, []);
  assert.deepEqual(openedPdfs, []);
  assert.deepEqual(recorded.webviewPanels, []);
});

test("a prose reference without a PDF opens the exact catalog row expanded and highlighted", async () => {
  const sibling = paperRow({ paper_key: `${CATALOG_ONLY.paper_key}extra`, title: CATALOG_ONLY.paper_key });
  const { panel, doc, deliver, send, close } = await mount(statePayload([FETCHED, CATALOG_ONLY, sibling]));
  await panel.openReference(`${CATALOG_ONLY.paper_key}:main.tex:2`);
  const state = postsOfType("state").at(-1)!;
  assert.equal(state.query, CATALOG_ONLY.paper_key);
  assert.deepEqual((state.payload as LiteratureStatePayload).papers.map((row) => row.paper_key), [CATALOG_ONLY.paper_key]);
  deliver(state);
  const row = doc.querySelector<HTMLElement>("#catalog .op-row")!;
  assert.equal(row.dataset.paperKey, CATALOG_ONLY.paper_key);
  assert.ok(row.classList.contains("expanded"));
  assert.ok(row.classList.contains("reference-focus"));
  assert.deepEqual(recorded.openExternal, []);
  await send({ type: "browse", query: "", sort: "tier" });
  assert.equal((postsOfType("state").at(-1)!.payload as LiteratureStatePayload).papers.length, 3);
  close();
});

test("prose navigation refreshes catalog membership and PDF availability at the click", async () => {
  const payload = statePayload([FETCHED]);
  const { panel, close } = await mount(payload);
  payload.papers = [];
  await panel.openReference(FETCHED.paper_key);
  assert.deepEqual(openedPdfs, [], "a removed registration cannot use an old PDF path");
  payload.papers = [{ ...CATALOG_ONLY, local_pdf: "/catalog/newly-downloaded.pdf" }];
  await panel.openReference(CATALOG_ONLY.paper_key);
  assert.deepEqual(openedPdfs, [{ path: "/catalog/newly-downloaded.pdf", page: undefined }]);
  assert.deepEqual(recorded.openExternal, []);
  close();
});

test("an unavailable catalog leaves prose navigation in place", async () => {
  resetVscodeMock();
  const panel = new LiteraturePanel({
    context: { extensionUri: vscode.Uri.file("/ext") } as unknown as vscode.ExtensionContext,
    client: { getLiteratureState: async () => { throw new Error("catalog unavailable"); } } as unknown as BackendClient,
    workspaceRoot: undefined,
    appendLine: (line) => logged.push(line),
  });
  await panel.openReference(FETCHED.paper_key);
  assert.deepEqual(recorded.openExternal, []);
  assert.deepEqual(recorded.webviewPanels, []);
  assert.ok(logged.some((line) => line.includes("catalog unavailable")));
});

test("a mapped citation passes its page and catalog PDF path to the configured opener", async () => {
  resetVscodeMock();
  logged.length = 0;
  const locations: unknown[] = [];
  const panel = makePanel(statePayload([FETCHED]), { pdfPageLookup: async (pdf, reference) => {
    locations.push({ pdf, reference });
    return 3;
  } });
  await panel.openReference(`${FETCHED.paper_key}:main.tex:18:eq:2`);
  assert.deepEqual(locations, [{ pdf: FETCHED.local_pdf, reference: {
    paperKey: FETCHED.paper_key, file: "main.tex", line: 18, endLine: 18, equation: "eq:2",
  } }]);
  assert.deepEqual(openedPdfs, [{ path: FETCHED.local_pdf, page: 3 }]);
  assert.deepEqual(recorded.openExternal, []);
  assert.ok(logged.some((line) => line.includes("SyncTeX") && line.includes("page 3")));
  assert.deepEqual(recorded.webviewPanels, []);
});

test("a citation without a SyncTeX location still opens the same PDF", async () => {
  resetVscodeMock();
  const panel = makePanel(statePayload([FETCHED]), { pdfPageLookup: async () => undefined });
  await panel.openReference(`${FETCHED.paper_key}:main.tex:18`);
  assert.deepEqual(openedPdfs, [{ path: FETCHED.local_pdf, page: undefined }]);
  assert.deepEqual(recorded.openExternal, []);
  assert.deepEqual(recorded.showErrorMessage, []);
});

// ---- Open PDF ------------------------------------------------------------------

test("both Open-PDF affordances render for a paper without a downloaded file, inert and explained", async () => {
  const { doc, close } = await mount(statePayload([CATALOG_ONLY]));

  const buttons = [...doc.querySelectorAll<HTMLButtonElement>(".op-link-action")];
  const rowAction = buttons.find((b) => b.textContent === "open")!;
  const detailAction = buttons.find((b) => b.textContent === "Open PDF")!;
  assert.ok(rowAction, "the row-hover action is present rather than omitted");
  assert.ok(detailAction, "the detail-panel action is present rather than omitted");

  for (const button of [rowAction, detailAction]) {
    assert.equal(button.disabled, true);
    assert.equal(button.title, PDF_NOT_DOWNLOADED);
  }
  close();
});

test("a downloaded paper's affordances are live and route the projection's own path", async () => {
  const { doc, posted, close } = await mount(statePayload([FETCHED]));

  const buttons = [...doc.querySelectorAll<HTMLButtonElement>(".op-link-action")].filter(
    (b) => b.textContent === "open" || b.textContent === "Open PDF"
  );
  assert.equal(buttons.length, 2);
  posted.length = 0;
  for (const button of buttons) {
    assert.equal(button.disabled, false);
    button.click();
  }
  assert.deepEqual(posted, [
    { type: "open_pdf", path: FETCHED.local_pdf },
    { type: "open_pdf", path: FETCHED.local_pdf },
  ]);
  close();
});

test("an unavailable PDF opener is reported", async () => {
  const { send, close } = await mount(statePayload([FETCHED]), { openPdf: undefined });

  await send({ type: "open_pdf", path: FETCHED.local_pdf });
  assert.deepEqual(recorded.openExternal, []);
  assert.deepEqual(openedPdfs, []);
  assert.deepEqual(recorded.showErrorMessage.at(-1), [
    "The OpenPhysics PDF opener is unavailable.",
  ]);
  close();
});

test("a refused open reaches the user, not only the Output channel", async () => {
  const { send, close } = await mount(statePayload([FETCHED]));

  await send({ type: "open_pdf", path: "/elsewhere/not-in-the-catalog.pdf" });
  const pdfRefusal =
    "Refused to open /elsewhere/not-in-the-catalog.pdf: no paper in the " +
    "current literature catalog reports it as its downloaded PDF.";
  assert.deepEqual(recorded.showWarningMessage.at(-1), [pdfRefusal]);
  assert.ok(logged.includes(pdfRefusal), "the Output line stays as the record");

  await send({ type: "open_url", url: "https://example.invalid/not-a-catalog-link" });
  const urlRefusal =
    "Refused to open https://example.invalid/not-a-catalog-link: it is not a " +
    "link the current literature catalog reports.";
  assert.deepEqual(recorded.showWarningMessage.at(-1), [urlRefusal]);
  assert.ok(logged.includes(urlRefusal), "the Output line stays as the record");

  // Neither refusal reached the configured PDF opener.
  assert.deepEqual(recorded.openExternal, []);
  assert.deepEqual(openedPdfs, []);
  close();
});

test("a configured PDF opener failure reaches the user", async () => {
  const { send, close } = await mount(statePayload([FETCHED]), { openPdf: async () => { throw new Error("cannot read PDF"); } });

  await send({ type: "open_pdf", path: FETCHED.local_pdf });
  assert.deepEqual(recorded.openExternal, []);
  assert.deepEqual(recorded.showErrorMessage.at(-1), [
    `Could not open PDF: ${FETCHED.local_pdf} — cannot read PDF`,
  ]);
  close();
});

test("the catalog's Open PDF action uses the configured opener", async () => {
  const { send, close } = await mount(statePayload([FETCHED]));

  await send({ type: "open_pdf", path: FETCHED.local_pdf });
  assert.deepEqual(openedPdfs, [{ path: FETCHED.local_pdf, page: undefined }]);
  assert.deepEqual(recorded.openExternal, []);
  assert.deepEqual(recorded.showErrorMessage, []);
  close();
});

test("a path the catalog never reported is refused before it reaches the PDF opener", async () => {
  const { send, close } = await mount(statePayload([FETCHED]));

  await send({ type: "open_pdf", path: "/etc/shadow" });
  assert.deepEqual(recorded.openExternal, []);
  assert.deepEqual(openedPdfs, []);
  assert.deepEqual(recorded.showErrorMessage, []);
  // Refusing silently made the click look like it did nothing. The method's own
  // contract promises the opposite, so the refusal leaves a line.
  assert.ok(
    logged.some((line) => line.includes("/etc/shadow") && line.includes("Refused")),
    `the refusal is reported: ${JSON.stringify(logged)}`
  );
  close();
});

test("every open attempt leaves a breadcrumb, success included", async () => {
  const { send, close } = await mount(statePayload([FETCHED]));

  await send({ type: "open_pdf", path: FETCHED.local_pdf });
  assert.ok(
    logged.some((line) => line.startsWith("Opening") && line.includes(String(FETCHED.local_pdf))),
    `the attempt is logged: ${JSON.stringify(logged)}`
  );
  close();
});

// ---- Open an external identifier link ------------------------------------------

const IDENTIFIED = paperRow({
  paper_key: "Callebaut:2025uye",
  title: "A paper with every identifier",
  identifiers: {
    inspire_texkey: "Callebaut:2025uye",
    arxiv_id: "2501.01234",
    doi: "10.1000/xyz123",
  },
});

test("each identifier renders as an anchor-shaped element carrying its URL", async () => {
  const { doc, posted, close } = await mount(statePayload([IDENTIFIED]));

  const links = [...doc.querySelectorAll<HTMLAnchorElement>("a")];
  const hrefs = links.map((link) => link.href);
  assert.ok(hrefs.includes("https://arxiv.org/abs/2501.01234"), JSON.stringify(hrefs));
  assert.ok(hrefs.includes("https://doi.org/10.1000/xyz123"), JSON.stringify(hrefs));
  // INSPIRE stores no record id, so the texkey addresses the search form — and
  // it is a link now rather than the inert text it used to be.
  assert.ok(
    hrefs.includes("https://inspirehep.net/literature?q=texkey%3ACallebaut%3A2025uye"),
    JSON.stringify(hrefs)
  );

  posted.length = 0;
  links.find((link) => link.href.startsWith("https://arxiv.org/"))!.click();
  assert.deepEqual(posted, [
    { type: "open_url", url: "https://arxiv.org/abs/2501.01234" },
  ]);
  close();
});

test("the host opens a URL the catalog's own identifiers reconstruct", async () => {
  const { send, close } = await mount(statePayload([IDENTIFIED]));

  await send({ type: "open_url", url: "https://doi.org/10.1000/xyz123" });
  assert.deepEqual(recorded.openExternal, ["https://doi.org/10.1000/xyz123"]);
  assert.deepEqual(recorded.showErrorMessage, []);
  close();
});

test("an external identifier link that fails to open is reported", async () => {
  const { send, close } = await mount(statePayload([IDENTIFIED]));
  responses.openExternal.push(false, new Error("no browser registered"));
  for (let attempt = 0; attempt < 2; attempt += 1) {
    await send({ type: "open_url", url: "https://doi.org/10.1000/xyz123" });
    assert.deepEqual(recorded.showErrorMessage.at(-1), [
      "Could not open https://doi.org/10.1000/xyz123 — no application on this machine opened it.",
    ]);
  }
  assert.deepEqual(openedPdfs, []);
  close();
});

test("the host refuses a URL the catalog does not report", async () => {
  // The permitted set is rebuilt from the payload's own identifiers and matched
  // by exact string equality: the webview may name a paper the catalog lists and
  // nothing else.
  const { send, close } = await mount(statePayload([IDENTIFIED]));

  await send({ type: "open_url", url: "https://evil.example/steal" });
  assert.deepEqual(recorded.openExternal, []);
  assert.ok(
    logged.some((line) => line.includes("https://evil.example/steal")),
    `the refusal is reported: ${JSON.stringify(logged)}`
  );
  close();
});

test("a URL that only looks like a catalog link is refused", async () => {
  const { send, close } = await mount(statePayload([IDENTIFIED]));

  await send({ type: "open_url", url: "https://arxiv.org/abs/2501.01234/../../etc" });
  assert.deepEqual(recorded.openExternal, []);
  close();
});

// ---- browse controls -----------------------------------------------------------

test("the toolbar carries a search box and the sort options", async () => {
  const { doc, close } = await mount(statePayload([FETCHED, CATALOG_ONLY]));

  assert.ok(doc.getElementById("catalogSearch"), "a search input");
  const options = [...doc.querySelectorAll<HTMLOptionElement>("#catalogSort option")].map(
    (o) => o.value
  );
  assert.deepEqual(options, ["tier", "year", "title", "added"]);
  assert.equal(
    (doc.getElementById("catalogSort") as HTMLSelectElement).value,
    "tier",
    "the default sort is selected on first render"
  );
  close();
});

test("the sort dropdown asks the host to re-arrange, and the host does", async () => {
  const { doc, posted, send, close } = await mount(statePayload([FETCHED, CATALOG_ONLY]));

  const select = doc.getElementById("catalogSort") as HTMLSelectElement;
  select.value = "title";
  posted.length = 0;
  select.dispatchEvent(new (doc.defaultView as unknown as Window & typeof globalThis).Event("change"));
  assert.deepEqual(posted, [{ type: "browse", query: "", sort: "title" }]);

  await send(posted[0]);
  const state = postsOfType("state").at(-1)!;
  assert.equal(state.sort, "title");
  // Title order puts the Amplitude paper first; tier order led with Maldacena.
  assert.deepEqual(
    (state.payload as { papers: LiteraturePaperRow[] }).papers.map((p) => p.paper_key),
    ["Parke:1986gb", "Maldacena:1997re"]
  );
  close();
});

test("a search narrows the posted catalog and the count says so", async () => {
  const { send, deliver, doc, close } = await mount(statePayload([FETCHED, CATALOG_ONLY]));

  await send({ type: "browse", query: "gluon", sort: "tier" });
  const state = postsOfType("state").at(-1)!;
  assert.deepEqual(
    (state.payload as { papers: LiteraturePaperRow[] }).papers.map((p) => p.paper_key),
    ["Parke:1986gb"]
  );
  assert.equal(
    (state.payload as { count: number }).count,
    2,
    "count stays the catalog's own size"
  );

  deliver(state);
  assert.equal(doc.getElementById("countLine")!.textContent, "1 of 2 papers");
  close();
});

test("a search matching nothing says so rather than claiming an empty catalog", async () => {
  const { send, deliver, doc, close } = await mount(statePayload([FETCHED, CATALOG_ONLY]));

  await send({ type: "browse", query: "no such paper", sort: "tier" });
  deliver(postsOfType("state").at(-1));
  const note = doc.querySelector("#catalog .empty-note")!;
  assert.equal(note.textContent, "No papers match this search.");
  close();
});

test("an empty catalog still points at registration", async () => {
  const { doc, close } = await mount(statePayload([]));

  assert.match(doc.querySelector("#catalog .empty-note")!.textContent!, /No papers registered yet/);
  close();
});

test("the browse state survives a catalog refresh", async () => {
  const { panel, send, close } = await mount(statePayload([FETCHED, CATALOG_ONLY]));

  await send({ type: "browse", query: "gluon", sort: "title" });
  await panel.refresh();
  const state = postsOfType("state").at(-1)!;
  assert.equal(state.query, "gluon");
  assert.equal(state.sort, "title");
  assert.deepEqual(
    (state.payload as { papers: LiteraturePaperRow[] }).papers.map((p) => p.paper_key),
    ["Parke:1986gb"],
    "the refresh re-renders the list the user is looking at"
  );
  close();
});

test("an unknown sort id falls back to the default instead of breaking the list", async () => {
  const { send, close } = await mount(statePayload([FETCHED, CATALOG_ONLY]));

  await send({ type: "browse", query: "", sort: "relevance" });
  const state = postsOfType("state").at(-1)!;
  assert.equal(state.sort, "tier");
  assert.equal((state.payload as { papers: LiteraturePaperRow[] }).papers.length, 2);
  close();
});

test("a reopened panel shows the search that is still narrowing its list", async () => {
  const first = await mount(statePayload([FETCHED, CATALOG_ONLY]));
  await first.send({ type: "browse", query: "gluon", sort: "title" });

  // The host holds the browse across the close, so the rebuilt webview must
  // not come back with an empty box above a list that is still filtered.
  const reopened = await first.reopen();
  assert.equal(
    (reopened.doc.getElementById("catalogSearch") as HTMLInputElement).value,
    "gluon"
  );
  assert.equal(
    (reopened.doc.getElementById("catalogSort") as HTMLSelectElement).value,
    "title"
  );
  assert.equal(reopened.doc.getElementById("countLine")!.textContent, "1 of 2 papers");
  assert.equal(reopened.doc.querySelectorAll("#catalog .op-row").length, 1);
  reopened.close();
});

test("a repost carrying the same browse leaves the search box alone", async () => {
  const { panel, doc, deliver, send, close } = await mount(
    statePayload([FETCHED, CATALOG_ONLY])
  );

  await send({ type: "browse", query: "gluon", sort: "tier" });
  deliver(postsOfType("state").at(-1));
  const input = doc.getElementById("catalogSearch") as HTMLInputElement;
  assert.equal(input.value, "gluon");

  // A catalog refresh reposts the same browse; the guard means the input is
  // not rewritten, so a selection or caret position in it survives.
  input.setSelectionRange(2, 5);
  await panel.refresh();
  deliver(postsOfType("state").at(-1));
  assert.equal(input.value, "gluon");
  assert.deepEqual([input.selectionStart, input.selectionEnd], [2, 5]);
  close();
});

// ---- the relevance note renders ------------------------------------------------

test("a paper's relevance note renders its math", async () => {
  const { doc, close } = await mount(
    statePayload([paperRow({ paper_key: "Rel:2020aaa", relevance: "fixes the $\\alpha'$ expansion" })]),
  );
  try {
    assert.deepEqual(mathSources(doc), ["\\alpha'"]);
    assert.match(doc.querySelector(".op-row-detail")!.textContent!, /fixes the/);
  } finally {
    close();
  }
});

test("markup in a paper's relevance note stays literal", async () => {
  const { doc, close } = await mount(
    statePayload([paperRow({ paper_key: "Rel:2020aaa", relevance: "<b>not bold</b>" })]),
  );
  try {
    const lines = [...doc.querySelectorAll(".op-detail-line")];
    const line = lines.find((el) => el.textContent!.startsWith("Relevance:"))!;
    assert.equal(line.querySelector("b"), null);
    assert.match(line.textContent!, /<b>not bold<\/b>/);
  } finally {
    close();
  }
});

test("the import zone names the state an imported item lands in, and its plural control", async () => {
  const { doc, close } = await mount(statePayload([]));
  try {
    const zone = doc.getElementById("zoneDocs")!;
    // The intake seeds a `draft` target per item (`_seed_file_target`), which is
    // the state the user reviews; "ready" would say the opposite.
    assert.match(zone.querySelector(".hint")!.textContent!, /each item seeds a draft target/);
    assert.equal(doc.getElementById("docsAddFolder")!.textContent, "Add folders…");
    assert.equal(doc.getElementById("docsAddFiles")!.textContent, "Add files…");
  } finally {
    close();
  }
});
