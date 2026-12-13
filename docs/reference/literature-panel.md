# Literature

**Literature** is the catalog of papers registered in your project, where you add papers, set how much the agents may build on each, and bring in documents and AI-chat transcripts. Open it from the side panel's **Literature** (under **Observe**), or run **OpenPhysics: Open Literature** from the Command Palette.

The panel has a toolbar of intake buttons across the top — **Register papers…**, **Import documents…**, **Add share link…** — a catalog **Search** box, a sort menu, and **Refresh**. Each intake button opens its own zone below. The catalog of registered papers, and the material you have imported, list beneath.

## The catalog

Each registered paper is a row. Collapsed, it shows a **build-upon** switch on the left, the title, and a meta line — the paper's key, its **tier**, any tags, and the year. Expanding the row shows the authors, links for the identifiers it has (arXiv, DOI, and INSPIRE key), and the relevance note you gave.

Sort the catalog by **Tier**, **Year**, **Title**, or **Added**. The **Search** box matches the title, key, tags, listed authors, and relevance note. When the Literature capability is switched off the catalog is empty and the panel says so; enable it under **Settings**.

### Tiers

A paper's **tier** says how fully it is held:

- **Tier 1** keeps metadata only — the citation, identifiers, abstract, and your relevance note.
- **Tier 2** means OpenPhysics has fetched the arXiv source, the PDF, or both: downloaded material lives in the project’s `literature/<folder>/` folder. There you can find `cite.bib`, a `source/` tree, `paper.pdf`, and, when available, an equation map — a lookup from the paper's numbered equations to where they sit in its source, so an agent can cite one.

A paper you register from this panel is tier 1; the panel has no control to promote a paper to tier 2. Fetching a paper's full source is the agents' job or a command-line **fetch**.

### The build-upon stance

The **build-upon** switch on each row sets whether the agents may build on that paper directly. With it on (**buildable**), agents may cite the paper as a foundation for graph results. With it off (**do not build**), agents treat its content as unvetted: a claim from it enters the project only after being independently re-derived and checked.

Newly registered papers take the project default, which is **buildable**; change it under **Settings → Capabilities → Literature** ("New registrations"). Imported documents and chat transcripts start at **do not build**, and their intake zones tell you to set the stance before importing.

### Opening a PDF

Each row carries an **Open PDF** button. It is active only once the paper's PDF is on disk; until then it is disabled and its tooltip says the PDF has not been downloaded yet. Downloading a paper's source and PDF is the agents' job (the *Scout*), or a command-line **fetch** — building the literature is its own task: [Build the literature](../how-to/build-the-literature.md).

In **VS Code Settings**, search for `openphysics.literature.pdfViewer`. **Prefer VS Code** (the default) uses an installed PDF editor and VS Code's existing editor association. If no PDF editor is available, or the opening command fails, it uses the system viewer. **System viewer** always uses the operating system's PDF application. To choose between installed VS Code viewers, use **Reopen Editor With… → Configure default editor** on a PDF tab. A viewer extension can display its own error without reporting a failed opening command; select **System viewer** if that happens.

Readable citations such as `[Sahoo 2018](Sahoo:2018lxl)` use the exact registered paper key. Clicking one opens the downloaded PDF with the same preference, or highlights its catalog entry if no PDF is available. The graph passage remains open. A citation can also include a source location, for example `[Sahoo 2018, equation 2](Sahoo:2018lxl:main.tex:120:eq:2)`.

Equation-page navigation is optional. It requires a usable `synctex` command and a matching `.synctex` or `.synctex.gz` file beside the PDF, plus a supported navigation option in the selected viewer. OpenPhysics does not compile a paper just to open it. Currently, native Linux Okular and Evince system defaults support page navigation; other viewers, including LaTeX Workshop and vscode-pdf, open the paper normally. The OpenPhysics output channel records a resolved page when the viewer cannot be directed there.

## Registering papers

**Register papers…** opens a zone with a box for one or more identifiers — arXiv ids, INSPIRE keys, or DOIs. Enter one paper per line. Separate alternate identifiers for the same paper with commas. Enter why the papers matter in the required relevance field. **Register** looks each up on INSPIRE first, then arXiv. A paper that resolves on neither is reported in the zone and does not enter the catalog — retype the identifier and register again.

## Importing documents and chats

Two zones bring in your own material; the panel and the wizard's step 2 share one intake path. Each imported item is copied into the project's import folder — a progress line shows while the copy runs — and seeds a **draft** target for the agents to review and build on, pre-filled with a deliverable so **Mark ready** takes no edit. A file's target is titled *Integrate onboarded material: «file»*; a transcript's, *Review transcript: «title»*. Your originals are untouched.

- **Import documents…** — **Add files…** and **Add folders…** stage local files; set each item's build-upon stance, then **Import**.
- **Add share link…** — paste a **ChatGPT** or **Claude** share link; the conversation is fetched when you add it and imported as a transcript. Set the stance, then **Import**.

A share link from anywhere else is refused with *Not a recognized chat share link. Supported: ChatGPT (chatgpt.com/share/…) or Claude (claude.ai/share/…).* Copy that conversation into a file and bring it in with **Add files…** instead. Importing a chat or a document is its own task: [Import a chat or document](../how-to/import-a-chat-or-document.md).

## Imported material

Below the catalog, an **Imported material** list shows the documents and chat transcripts you have brought in — each document by its path, each transcript by its title (labelled *ChatGPT transcript* or *Claude transcript*) — with a **build-upon** switch on each, so you can change an imported item's stance after importing it. The list is present only once you have imported something.

Each row also carries a **Remove from project…** control (the **✕**): it deletes the imported copy and its entry. The draft target seeded with the import goes too while it is still untouched; a target you have already worked on stays, and only its link to the removed material is cleared.

![The Literature panel with a tier-2 paper expanded: its build-upon switch, identifiers, relevance, and Open PDF](../img/literature-tier-2_v1.0.0.png)

---

[Front page](../README.md) · **Previous:** [Communications](communications.md) · **Next:** [Activity Log](activity-log.md)

**See also:** [Literature](../understanding/literature.md) · [Build the literature](../how-to/build-the-literature.md) · [Import a chat or document](../how-to/import-a-chat-or-document.md) · [glossary](../understanding/glossary.md)
