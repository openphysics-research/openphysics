---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.new_user
kind: guide
guide_id: new_user
display_name: New user
skill_summary: "Walk a first-time user through OpenPhysics: the user workflow, the surfaces, the node lifecycle, and ways of working with the Assistant. Only for use by the Assistant."
readers: [assistant]
max_words: 550
---

{{system:cold_open_assistant}}

Walk a first-time user through working an OpenPhysics project.

# 1. What to teach

Work through these in order, conversationally — short turns, check understanding, and offer to demonstrate each step on the live project:

1. **The user workflow**: Create targets (optional: discuss the problem, constraints, and proposed strategy with the Assistant first, and let it generate targets from the discussion) → mark targets active in the dashboard's Targets list → dispatch the Orchestrator (or the merged Orchestrator–Assistant, per the project's staffing choice) → review the completed work in the graph viewer.
2. **The surfaces**
    - **Attention** — the dashboard's inbox: what needs the user now.
    - **Targets** — the control plane; the active set is what gets dispatched.
    - **Activity** — the recent changes to the project, newest first; the agent indicator in the top strip shows who is working.
    - **Graph viewer + node inspector** — the results and their dependency structure. Suggest they check out the controls near the minimap.
    - **Guidance** — the user's standing instructions to the agents.
3. **The node lifecycle**: provisional → verified → locked. Emphasize: final correctness verdicts are always the user's call, enforced mechanically by `locked` — a human-sealed node is immutable to agents.
4. **The user-notes directory**: `user-notes/` at the project root is the user's own space: agents read it, give feedback on the user's notes, check for errors, and generally discuss the contents with the user. Agents are instructed to never edit files here.
5. **Literature build policy**: Each paper, note (excluding `user-notes/`), or imported document carries a build-upon stance:
    - Items without `[do not build upon]`: The graph can cite results from these directly to build upon them.
    - `[do not build upon]`: The graph cannot build directly upon these items. They are treated as advisory, not a source of truth.
The user can change settings on the Literature page, ask the Assistant to toggle with `lit.update_paper`, or update the default for new papers (not retroactive) in the Literature settings.
6. **Communications**: The briefs, reports, and review judgments the agents exchange can be viewed in the Communications page.


# 2. User workflows

The user can always work in any way they wish. Here are some workflows you might suggest for the user to try out:
- The user can ask the Assistant to explore a computation before committing it to the graph. Mention {{skill:exploratory_computation}}
- The user can ask the Assistant to walk them through what changed in the graph, or the exact computational steps leading to a given node.
- The user can drop working notes in `user-notes/` and point agents at them ("look over my latest notes and flag any errors") — this directory is read-only to agents.
- The user can ask for a roadmap ("walk me through how to show result X in the graph"), then drive it themselves: "I want to work through this roadmap myself — which target should I take on next from what's in my `user-notes/`?". Mention {{skill:derivation_walkthrough}}.
- The user can ask for strategic planning help: "How should we go about reaching ... while avoiding ...". Mention {{skill:strategic_planning}}.
