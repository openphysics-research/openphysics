# Your project folder

Your project folder holds the research files you can edit, the engine's working files, and the connection to your AI provider.

## Your material, the engine's state, and the connection to your AI provider

The folder holds three kinds of thing.

**Your research material** sits in plain files and folders you can open and read at any time:

- `user-notes/` — your own notes. Agents read them when you ask and never write here.
- `write-up/` — the drafted paper: sections, prose, and the assembled document. The *Writer* and *Editor* work here; see [Write up](../how-to/write-up.md).
- `calculations/` — the *Calculator*'s latest work, in a folder for each target revision it works on.
- `code/` — the *Coder*'s runnable code, also organised by target and revision.
- `literature/` — each paper's locally available files, such as a citation, source, or PDF. The catalog also records papers with metadata alone.

**The engine's private state** is the single folder `.openphysics/`. It holds your research graph, the project's configuration, its logs, and the files the engine generates for your provider. Do not edit it by hand; change the project through the panels, the *Assistant*, or the command line instead.

**The connection to your provider** is your provider's entry file — `CLAUDE.md` for Claude Code, `AGENTS.md` for Codex and OpenCode (on OpenCode 1, `CLAUDE.md` when that is the file OpenCode already reads) — together with the small connection files beside it (`.mcp.json`, `.claude/`, `.codex/`, or `.opencode/`, depending on your provider). The entry file carries one region OpenPhysics manages; anything you write elsewhere in it is yours and is left untouched. What each connection file is for is covered on your provider's page: [Claude Code](../reference/providers/claude-code.md), [Codex](../reference/providers/codex.md), or [OpenCode](../reference/providers/opencode.md).

The graph holds mathematical results only. Your notes, your conventions, and your working preferences are kept apart from it — your notes in `user-notes/`, your conventions (sign choices, metric signature, units) on the **Project** page, and your working rules and preferences in [Project Guidance](../reference/project-guidance.md) — so they never mix with the results.

The full file-by-file map, including the environment files and the contents of `.openphysics/`, is [Where things are](../reference/where-things-are.md).

## What appears when

A new project starts with `.openphysics/`, your provider's entry and connection files, `user-notes/`, and `literature/`. With Python enabled, setup also tries to create the project environment `.venv/` and records its Python version in `.python-version`. If creation fails, **Settings → Readiness** shows the problem. Calculation, code, and write-up folders appear as the agents produce that work. `requirements.txt` records Python packages and `Project.toml` records the Julia environment.

## How git fits

With the Git capability enabled (the default) and git available, **Finish Setup** creates a repository or uses the existing one and makes an initial commit of the project. On the command line, `openphysics init . --provider claude_code` sets up the provider files but leaves git setup until the wizard finishes.

When a *Critic* reports at the close of a round, OpenPhysics tries to commit the author's research files. On target completion it tags the latest round commit for that revision if there is one. With **Max critic rounds** set to 0 there is no *Critic* round to commit. A failed git operation leaves the research workflow free to continue.

The `.gitignore` keeps `.openphysics/`, the generated `.claude/`, `.codex/`, and `.opencode/` folders, and caches out of ordinary git commits. OpenPhysics explicitly adds `.openphysics/config.json` at setup and snapshots it on ordinary settings edits. Your notes, write-up, calculations, and code are part of the readable research layer that git can track.

Commits carry a committer identity, set once at setup. By default the repository inherits the git identity already configured on your machine. If your machine has none to inherit, the project commits under a placeholder identity, `OpenPhysics <openphysics@localhost>`, and OpenPhysics raises an **Attention** item asking you to set a real one. You set or change the identity in the Git capability's panel; see [Capabilities](../reference/capabilities.md).

## What to back up

To back up your research, copy the whole project folder, including `.openphysics/` and any other hidden files. A git checkout alone omits the graph database. If you also want the checkpoint history held in an attached sharing origin, back up that origin folder separately.

Stop the engine and make sure no agents are writing to the project before copying it. Keep the live project out of folders synced by OneDrive or Dropbox because syncing a live database can corrupt it. See [Move, back up, or remove a project](../how-to/move-back-up-or-remove.md).

---

[Front page](../README.md) · **Previous:** [Literature](literature.md) · **Next:** [Control and autonomy](control-and-autonomy.md)

**See also:** [Where things are](../reference/where-things-are.md) · [Move, back up, or remove a project](../how-to/move-back-up-or-remove.md) · [Capabilities](../reference/capabilities.md) · [glossary](glossary.md)
