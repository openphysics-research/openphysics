# Literature

Use this page to understand what a registered paper contributes to your project, what its tier and build-upon stance mean, and where to find its files.

## How a paper enters the project

You can register papers yourself or ask the *Scout* to find relevant work.

- On the **Literature** panel, choose **Register papers…** and enter an INSPIRE texkey, arXiv identifier, or DOI. Put aliases for the same paper on one line. OpenPhysics tries INSPIRE first. If an arXiv identifier fails there, it tries arXiv. The registration result identifies any paper it could not resolve.
- The *Scout* searches for papers and records each paper's relevance and tier. See [Build the literature](../how-to/build-the-literature.md) for the procedure.

With literature enabled, finishing setup also looks for paper identifiers in your research question and conventions. Searches use INSPIRE and arXiv. Google Scholar search is available when you enable the `capabilities.literature.scholar_enabled` project setting, which is off by default and has no switch in the panels; see [Capabilities](../reference/capabilities.md#literature). Your own notes and earlier conversations come in as [imported documents and chat transcripts](../how-to/import-a-chat-or-document.md).

## Tiers

A paper's **tier** says how fully it is held.

- **Tier 1** keeps metadata only: the title, authors, identifiers, abstract, and your relevance note.
- **Tier 2** means OpenPhysics has fetched the arXiv source, the PDF, or both. If you need a particular file, check which download succeeded.

A new paper registered from the panel starts at tier 1. Ask the *Scout* to fetch it, or use the [command-line fetch](../reference/headless-cli.md#literature).

## The build-upon stance

The **Build upon** switch on each paper tells agents how they may use it.

- With the switch on, agents may cite the paper directly as a foundation for a result.
- With it off, agents treat the content as advisory. A claim from the paper enters the graph only after being independently re-derived and checked.

A newly registered paper takes the project default, which is on (**buildable**). Change the default under **Settings → Capabilities → Literature → New registrations**, or change the switch on an individual paper. Imported documents and chat transcripts start with the switch off.

## What the Scout and the Digester do

Two agents work the literature.

- The *Scout* surveys and registers. It searches INSPIRE, arXiv, and — when enabled — Scholar, decides each paper's tier, and writes the catalog entries.
- The *Digester* reads registered papers and records notes when enabled. When mathematical extraction is enabled, it can also produce draft results with references back to the paper. It labels uncertain claims in its sources.

## Where a paper lives on disk

Look under `literature/<folder>/` for `cite.bib` if the catalog has BibTeX, `source/` for downloaded source, and `paper.pdf` for the downloaded PDF. Equation indexing can also produce `.eqmap.json` to help locate a numbered equation.

The folder name is a filesystem-safe form of the paper's identifier. Cite the paper by its catalog key. A tier-1 paper can already have a folder containing `cite.bib`.

---

[Front page](../README.md) · **Previous:** [The graph](the-graph.md) · **Next:** [Your project folder](your-project-folder.md)

**See also:** the [Literature panel](../reference/literature-panel.md) · [Build the literature](../how-to/build-the-literature.md) · [Import a chat or document](../how-to/import-a-chat-or-document.md) · [capabilities](../reference/capabilities.md) · [glossary](glossary.md)
