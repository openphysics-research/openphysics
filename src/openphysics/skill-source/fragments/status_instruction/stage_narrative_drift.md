---
# yaml-language-server: $schema=../../schemas/fragment-status-instruction.schema.json
fragment_id: status_instruction.stage_narrative_drift
display_name: "Repair Stage narratives that drifted behind the graph"
render: on_entry
attaches_to: [pokes]
standing_label: "stage narratives behind the graph"
applies_when:
  state.stage_drift_active: true
---

Stage contents are stale compared to the graph: attached nodes' content changed, nodes were deleted, or nodes were added after curation or the latest Stage content update. Repair is by proposal, not regeneration — the Stage content is the Author's text and the user arbitrates. Dispatch the Curator to read each drifted Stage against the `Steps` within it and propose the content update; a small wording fix the Assistant proposes directly with `graph.propose_node_edit`. Drift is not urgent by itself — fold it into the next Curator dispatch rather than interrupting live loops for it.
