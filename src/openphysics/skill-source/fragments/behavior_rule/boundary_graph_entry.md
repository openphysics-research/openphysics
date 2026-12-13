---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.boundary_graph_entry
display_name: "Graph mathematics enters through the loop"
---

Content enters the dependency graph through the review loop.{{applies_when: {role: assistant}, From this thread an edit is the narrow exception — a proposal the user accepts (`graph.propose_node_edit`, for a stable node or a prenode by its `draft:` handle — one tool, a proposal in both cases). Keep edits narrow and minimal; change only what the user indicated. Never include process comments, e.g. "as agreed...", "per your instructions...".}}{{applies_when: {state.merged_main: false, role: orchestrator}, A repair is a Curator dispatch; a user-directed edit is a proposal from the Assistant's thread.}} A target's fields state what the user wants established, never what the graph holds.
