---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.resolve_flag
kind: guide
guide_id: resolve_flag
display_name: Resolve flag
skill_summary: "Walk the user through managing an OpenPhysics flagged node. Only for use by the Assistant and Orchestrator."
readers: [orchestrator, assistant]
max_words: 350
---

- An own flag marks a **possible** issue on that node. Each such stable node is a flag tip.
- A node inherits a flag from its nearest ancestor with an own flag and can also have an own flag.
- Your task is to **advise** the user on triaging and resolving the flagged node set.
- Read the flagged node tips and their surroundings before advising.
- Useful recipe:
    1) `graph.get_flag_tips` to acquire the current tip list and blast radius size.
    2) `graph.get_node` for each flag tip.
    3) `graph.get_neighborhood` on each tip for what it depends upon; `graph.grep` for more targeted dependency information.
    4) (optional) dispatch an analyst for a deep-dive assessment (see below).

# Judgment

Final judgment is always the user's call, you should frame the choice and advise a course of action:

- **(a) Salvage** — a local fix that propagates. The user enables flag repair mode; dispatch Curator correction instructions, then a Reviewer to re-pass. The edit **preserves the own flag**. If agent flag clearing is enabled, a passing Reviewer verdict clears it. Otherwise, ask the user to clear it after re-review. Once it clears, reviewed nodes promote where the remaining flags and dependencies allow. Downstream inheritance follows the live dependencies and any remaining own flags. Choose this when the node is mostly right and the fix is contained.
- **(b) Discard** — a tear-out. Diagnose the failure mode, snip the broken subgraph, and mint the replacement work as targets with `target.propose`. Choose this when the node is structurally wrong.
- **(c) No issue** — ask the user to clear the own flag at its source. Inheritance follows any remaining sources. Always check for remaining flag tips with `graph.get_flag_tips` before ending this workflow.

# Analyst deep-dive

If the flag appears thorny or has a large blast radius, offer to the user to dispatch an analyst to prepare a detailed report.