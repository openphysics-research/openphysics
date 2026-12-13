# Write up

Turn verified results and cited papers into a LaTeX manuscript with the writing agents.

## Before you start

In **Settings → Capabilities**, enable **LaTeX** and check that your TeX installation is available; see [Capabilities](../reference/capabilities.md#latex). Have the graph results you want to use verified, as [The graph](../understanding/the-graph.md) describes, and identify the papers you want cited.

## Write up

1. Set a target for the write-up. On the **Dashboard**, choose **+ Add target** and give it the paper, or the sections you want, as its deliverable. Press **Mark ready**, which readies the target and activates it in one step. You can instead ask the *Assistant* to propose the target as a **draft**; review it and press **Mark ready** yourself.
2. Start the *Orchestrator* in your AI provider's chat: type `/openphysics-orchestrator` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-orchestrator` in Codex, and `@openphysics-orchestrator` in OpenCode 2.
3. The *Editor* plans the write-up first: it produces a section-by-section outline and reports it for your approval before any drafting begins. Approve the outline, or send it back with changes.
4. A *Writer* drafts each section in LaTeX under `write-up/`. Each claim must follow from a verified result or a paper cited in the brief. With review enabled, the *Writer-Critic* checks the draft against those sources. Read its report for requested changes. If the review runs out of rounds, use [Handle a blocked target](handle-a-blocked-target.md).
5. The *Editor* assembles the approved sections into the finished document, resolving cross-references and harmonizing notation, and the LaTeX capability compiles it.

## What you should see

A `write-up/` folder at the project root holding `main.tex`, the drafted `sections/`, an `img/` folder for figures, and — once the *Editor* has assembled and compiled the document — the built PDF. Where the project keeps several documents, each has its own folder, `write-up/<name>/`, holding `<name>.tex` with its own `sections/` and `img/`.

## If something is off

- **A result you expected is missing from the draft.** The writing agents draft only from verified results and cited papers; anything still provisional, flagged, or unsupported is left out rather than asserted, and comes back to you as an open question.
- **You cannot find a *Critic*'s verdict.** A *Writer-Critic*'s round report is on the [Communications](../reference/communications.md) page, with the other briefs and reports.
- **Where to put your own notes.** Keep them in `user-notes/`. The *Writer* and *Editor* work in `write-up/`. See [Your project folder](../understanding/your-project-folder.md).

---

[Front page](../README.md) · **Previous:** [Switch provider](switch-provider.md) · **Next:** [Work headless](work-headless.md)

**See also:** [The agents](../understanding/the-agents.md) · [Capabilities](../reference/capabilities.md) · [Where things are](../reference/where-things-are.md) · [Your project folder](../understanding/your-project-folder.md)
