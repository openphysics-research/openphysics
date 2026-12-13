---
# yaml-language-server: $schema=../../schemas/fragment-status-instruction.schema.json
fragment_id: status_instruction.stale_composition_thread_pinned
display_name: "Wind down a thread whose composition changed"
render: on_entry
attaches_to: [composition_state]
standing_label: "composition stale"
applies_when:
  state.stale_surfaces: thread_pinned
---

Finish the step in flight, then have the user start a fresh thread.
