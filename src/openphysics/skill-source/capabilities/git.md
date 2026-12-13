---
# yaml-language-server: $schema=../schemas/skill-block-capability.schema.json
block_id: capability.git
kind: capability
capability_id: git
display_name: Git

render_as_separate_skill_file: true
# Renders only when a role attaches it via capability_skills (the attachment set
# is the file-authoring roles); active-gated, so an absent/disabled git composes
# nothing. Because attachment renders it, this stays false.
render_when_unattached: false

skill_summary: "git conventions for OpenPhysics projects."

pointer: "This project is a git workspace. Use the `openphysics-git` skill for OpenPhysics use conventions."

max_words: 300
---

This project is a git workspace. Version-track your durable outputs — the files you write or register under the project's tracked directories (working directories, `literature/`, `write-up/`) — with git through the regular `Bash` tool. (If `git status` reports no repository, tell the user rather than initializing one yourself.)

Never run `git config` yourself. If a commit fails for want of a committer identity, report it.

## When to commit

- Commit at the **end of each turn**.
- If your work has natural subdivisions — a Calculator working the suggested Stages of a target, a Writer drafting successive sections — commit at **each completed subdivision**, not only at the end.

## How to commit

- Stage and commit only the paths you wrote, with `--only`, so a commit never sweeps another agent's in-progress work: `git add -- <paths>` then `git commit -m "type(scope): summary" --only -- <paths>`. Put `-m "…"` before the `--` pathspec separator; a flag after `--` is read as a path.
- **Message convention:** `type(scope): summary` (`feat`, `fix`, `docs`, `refactor`, …). If a convention here does not cover your case, read `git log` first and match the existing style.
- Work on the **default branch only** — do not create branches.
- Commit autonomously as you work; you do not need to ask first.

## Never stage

- `.openphysics/` (including your `.openphysics/record/…` audit dir), `.claude/`, `.codex/` — daemon-owned runtime and rendered artifacts, git-ignored at setup.
- Secrets or credentials.
- The `.gitignore` managed block is **append-only**: never remove or reorder its entries. You may append a new ignore for something you generated.
