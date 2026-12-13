# Build the literature

Register the papers your project uses and tell the agents which ones they may build on.

Skills are shown with a leading `/`: type `/openphysics-orchestrator` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-orchestrator` in Codex, and `@openphysics-orchestrator` in OpenCode 2.

## Register papers

1. Open **Literature** under **Observe** in the side panel, or run **OpenPhysics: Open Literature** from the Command Palette.
2. Click **Register papers…**. Enter one paper per line. If you have several identifiers for the *same* paper, separate those with commas. You can use an INSPIRE key, arXiv ID, or DOI.
3. Write a relevance note in **Why these papers matter to the project (required)** and click **Register**. OpenPhysics looks up identifiers on INSPIRE and can fall back to arXiv for an arXiv ID. If a paper cannot be resolved, check the identifier in that line and try again.
4. Use the build-upon switch on each row to say whether the agents may cite that paper as a foundation or must independently re-derive its results. New papers start with the choice under **Settings → Capabilities → Literature → New registrations**, initially on (**buildable**).

## Get the papers you need

Registration adds a new paper at tier 1, with its metadata. To fetch the source and PDF of a paper with an arXiv ID, run `openphysics literature fetch <identifier>` in a terminal in the project folder. Fetch looks up the identifier online first; for a paper already in the catalog it carries on from the catalog's record when that lookup fails. The source and PDF can arrive independently. A successful fetch raises the paper to tier 2. Expand its row and choose **Open PDF** when the PDF is available. The other literature commands are in the [Headless CLI](../reference/headless-cli.md#literature) reference.

To build the catalog by survey, start the *Orchestrator* in your AI provider’s chat with `/openphysics-orchestrator` and describe the question. The *Scout* searches for papers, recommends tiers, and registers its selections with relevance notes. Ask for a *Digester* when you want notes on a registered paper or particular results extracted as drafts. Its brief and project settings determine which it produces. The *Scout* can also search Google Scholar when the project setting `capabilities.literature.scholar_enabled` is turned on. It starts off and has no switch in the panels; see [Capabilities](../reference/capabilities.md#literature).

The catalog shows one row per paper, with its tier and any tags. For the meaning of tiers and stances, see [Literature](../understanding/literature.md).

---

[Front page](../README.md) · **Previous:** [Explore with the Assistant](explore-with-the-assistant.md) · **Next:** [Get a plan](get-a-plan.md)

**See also:** [Literature](../understanding/literature.md) · the [Literature panel](../reference/literature-panel.md) · [capabilities](../reference/capabilities.md) · [Import a chat or document](import-a-chat-or-document.md)
